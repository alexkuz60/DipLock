"""Тесты скрипта пересчёта результатов (`scripts/recalc_results.py`).

Сам пересчёт — тяжёлые расчёты (ЭЭГ, BEM, отчёт), поэтому проверяется то, что
можно проверить быстро: восстановление параметров из сохранённых записей,
подбор полос и `meta` задачи (по ним работает хранение «один текущий результат
на ключ» и UI), план по БД без запуска расчётов.
"""
import asyncio
from datetime import datetime, timedelta

import pytest
from sqlalchemy import select

from app.core.config import settings
from app.models import db as db_module
from app.models.db import Analysis, AnalysisBand, ReportBandSummary, ReportRun, init_db
from app.services.dipole_batch import BandSpec, DipoleBatchParams
from app.services.dipole_scanner import DipoleRefineParams
from app.services.job_manager import Job
from app.services.report import ReportParams
from scripts import recalc_results

_BASE = datetime(2026, 1, 1, 12, 0, 0)


def test_scan_params_restores_from_params_json():
    """``params_json`` быстрого расчёта → те же параметры (полоса — кортеж)."""
    params = recalc_results._scan_params({
        "filter_band": [1.0, 45.0],
        "notch_hz": 50.0,
        "epoch_length_ms": 1000.0,
        "reference": "average",
        "reference_channels": None,
        "grid_mm": 7.0,
    })

    assert params.filter_band == (1.0, 45.0)
    assert params.notch_hz == 50.0 and params.grid_mm == 7.0
    assert params.epoch_length_ms == 1000.0 and params.reference == "average"


def test_preprocess_params_tolerates_unknown_fields():
    """Неизвестные поля старого ``params_json`` не роняют восстановление."""
    params = recalc_results._preprocess_params({
        "stage": "epochs", "epoch_length_ms": 2000.0,
        "filter_band": [0.5, 45.0], "legacy_field": 1,
    })

    assert params.epoch_length_ms == 2000.0
    assert params.filter_band == (0.5, 45.0)
    assert recalc_results._preprocess_params(None).epoch_length_ms == 2000.0


def test_band_spec_labels_catalog_and_custom():
    """Именованная полоса — ключ каталога; «своя» — подписью диапазона."""
    catalog_key = next(iter(settings.freq_bands))
    named = recalc_results._band_spec(catalog_key, 0.5, 2.0)
    custom = recalc_results._band_spec("custom:2.5-4", 2.5, 4.0)

    assert isinstance(named, BandSpec) and named.label == catalog_key
    assert custom.band_key == "custom:2.5-4" and custom.label == "2.5–4 Гц"


def test_job_meta_carries_recording_and_retention_fields():
    """``meta`` задачи пересчёта: ключ хранения (эпоха у уточнения) и манифест."""
    from tests.test_recording_store import _recording as make

    rec = make("rec-recalc-meta")
    scan = recalc_results._scan_params({"grid_mm": 7.0, "epoch_length_ms": 1000.0})
    refine = recalc_results.Task(
        kind="dipole_refine", recording_id=rec.recording_id, filename=rec.filename,
        params=DipoleRefineParams(scan=scan, epoch_index=3, halfwin_ms=0.0),
        extra_meta={"epoch_index": 3, "halfwin_ms": 0.0},
    )
    job = recalc_results._job_for(refine, rec, {"recording_id": rec.recording_id})

    assert isinstance(job, Job) and job.status == "succeeded"
    assert job.meta["recording_id"] == rec.recording_id
    assert job.meta["epoch_index"] == 3  # ключ хранения уточнения — по эпохе
    assert job.meta["params_sig"].startswith("DipoleRefineParams(")

    batch_task = recalc_results.Task(
        kind="dipole_batch", recording_id=rec.recording_id, filename=rec.filename,
        params=DipoleBatchParams(bands=[
            BandSpec("alpha", 8.0, 13.0, "alpha"), BandSpec("beta", 13.0, 30.0, "beta"),
        ]),
    )
    batch_job = recalc_results._job_for(batch_task, rec, {"recording_id": rec.recording_id})
    assert batch_job.meta["bands"] == ["alpha", "beta"]


def test_plan_takes_latest_package_and_report_per_recording():
    """План: последний пакет записи (не занятый отчётом) и последний отчёт."""
    rec_id = "rec-recalc-plan"
    asyncio.run(_seed(rec_id))

    tasks = asyncio.run(recalc_results._plan(("dipole_batch", "report")))
    own = {task.kind: task for task in tasks if task.recording_id == rec_id}
    assert set(own) == {"dipole_batch", "report"}
    batch = own["dipole_batch"]
    assert [band.band_key for band in batch.params.bands] == ["alpha", "beta"]
    assert batch.params.grid_mm == 4.0 and batch.params.epoch_length_ms == 2000.0
    report = own["report"]
    assert isinstance(report.params, ReportParams)
    assert report.params.band_keys == ["alpha"] and report.params.grid_mm == 4.0


async def _seed(rec_id: str) -> None:
    """Два пакета (старый и новый) + отчёт со своим ``analyses``."""
    await init_db()
    async with db_module.AsyncSessionLocal() as session:
        for order, grid in ((1, 3.0), (2, 4.0)):
            package = Analysis(
                recording_id=rec_id, kind="fast_grid", job_id=f"{rec_id}-pkg-{order}",
                grid_mm=grid, epoch_length_ms=2000.0, reference="average",
                created_at=_BASE + timedelta(minutes=order),
            )
            session.add(package)
            await session.flush()
            for key in ("alpha", "beta"):
                session.add(AnalysisBand(
                    analysis_id=package.id, band_key=key, band_hz_lo=8.0,
                    band_hz_hi=13.0, state="ok", n_points=1,
                ))
        report_analysis = Analysis(
            recording_id=rec_id, kind="fast_grid", job_id=f"{rec_id}-rep-analysis",
            grid_mm=4.0, created_at=_BASE + timedelta(minutes=10),
        )
        session.add(report_analysis)
        await session.flush()
        run = ReportRun(
            recording_id=rec_id, analyses_id=report_analysis.id,
            job_id=f"{rec_id}-report", created_at=_BASE + timedelta(minutes=10),
        )
        session.add(run)
        await session.flush()
        session.add(ReportBandSummary(report_run_id=run.id, band_key="alpha", n_points=1))
        await session.commit()


async def _cleanup(rec_id: str) -> None:
    from app.services import results_store

    await init_db()
    async with db_module.AsyncSessionLocal() as session:
        runs = list((await session.scalars(
            select(ReportRun.id).where(ReportRun.recording_id == rec_id)
        )).all())
        await results_store._drop_reports(session, [int(value) for value in runs])
        analyses = list((await session.scalars(
            select(Analysis.id).where(Analysis.recording_id == rec_id)
        )).all())
        await results_store._drop_analyses(session, [int(value) for value in analyses])
        await session.commit()


@pytest.fixture(autouse=True)
def clean_state():
    """Строки тестовых записей убираются до и после (tmp-БД общая с соседями)."""
    for rec_id in ("rec-recalc-plan", "rec-recalc-meta"):
        asyncio.run(_cleanup(rec_id))
    yield
    for rec_id in ("rec-recalc-plan", "rec-recalc-meta"):
        asyncio.run(_cleanup(rec_id))

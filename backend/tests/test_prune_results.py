"""Уборка накопленных результатов (`scripts/prune_results.py`, правка 18.12.2026).

С 18.12.2026 БД и файлы задач хранят **один текущий результат на ключ**
(вид × запись × объект): новый прогон заменяет прежний. Скрипт приводит к этому
виду данные, накопленные до правки («история, не UPSERT»). Проверяем: план
ничего не меняет, ``--apply`` оставляет по одному прогону на ключ, а дети
удалённых прогонов не остаются сиротами.
"""
import asyncio
import json
import os
from datetime import datetime, timedelta

import pytest
from sqlalchemy import func, select

from app.core.config import settings
from app.models import db as db_module
from app.models.db import (
    Analysis,
    AnalysisBand,
    Dipole,
    DipolePoint,
    EpochRecord,
    ReportBandSummary,
    ReportRun,
    Session,
    init_db,
)
from app.services import job_store, results_store
from scripts import prune_results

_BASE = datetime(2026, 1, 1, 12, 0, 0)


@pytest.fixture(autouse=True)
def isolated_jobs(tmp_path, monkeypatch):
    """Файлы задач — во временный каталог: тесты не пишут в рабочий data/results."""
    results = tmp_path / "results"
    results.mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(settings, "results_dir", str(results))
    monkeypatch.setattr(settings, "job_store_enabled", True)
    monkeypatch.setattr(settings, "job_result_max_bytes", 2_000_000)
    return results


def _write_job(job_id: str, *, order: int, kind: str, status: str = "succeeded", **meta) -> None:
    """Файл задачи с явным mtime: порядок «старые → новые» — часть проверки."""
    record = {
        "version": job_store.RECORD_VERSION,
        "job_id": job_id,
        "kind": kind,
        "filename": "rec.edf",
        "status": status,
        "saved_at": "2026-01-01T00:00:00+00:00",
        "meta": meta,
        "result": {"value": order} if status == "succeeded" else None,
    }
    path = job_store.job_path(settings, job_id)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as handle:
        handle.write(json.dumps(record))
    stamp = 1_700_000_000.0 + order
    os.utime(path, (stamp, stamp))


def _job_ids() -> set[str]:
    """id файлов задач на диске."""
    return {os.path.basename(path).removesuffix(".json") for path in job_store.record_files(settings)}


def test_plan_job_files_keeps_last_success_and_newer_failure():
    """Внутри ключа остаётся последний успех и более новый сбой (как при записи)."""
    _write_job("dip-1", order=1, kind="dipoles", recording_id="rec-1")
    _write_job("dip-2", order=2, kind="dipoles", recording_id="rec-1")
    _write_job("dip-3", order=3, kind="dipoles", status="failed", recording_id="rec-1")
    # Стадии предподготовки — разные ключи, живут рядом
    _write_job("pre-art", order=4, kind="preprocess", recording_id="rec-1", stage="artifacts")
    _write_job("pre-epo", order=5, kind="preprocess", recording_id="rec-1", stage="epochs")
    # Без recording_id (сравнение пары, ИИ) — не трогаем
    _write_job("cmp-1", order=6, kind="compare")

    kept, removed = prune_results.plan_job_files(settings)
    assert set(kept) == {"dip-2", "dip-3", "pre-art", "pre-epo", "cmp-1"}
    assert removed == ["dip-1"]


def test_main_dry_run_changes_nothing():
    """Без --apply скрипт только печатает план: файлы задач на месте."""
    _write_job("dip-1", order=1, kind="dipoles", recording_id="rec-1")
    _write_job("dip-2", order=2, kind="dipoles", recording_id="rec-1")

    assert prune_results.main(["--no-db"]) == 0
    assert _job_ids() == {"dip-1", "dip-2"}


def test_main_apply_removes_old_job_files():
    """--apply оставляет один текущий результат на ключ (файлы задач)."""
    _write_job("dip-1", order=1, kind="dipoles", recording_id="rec-1")
    _write_job("dip-2", order=2, kind="dipoles", recording_id="rec-1")

    assert prune_results.main(["--apply", "--no-db"]) == 0
    assert _job_ids() == {"dip-2"}


async def _sessions(**filters) -> list[Session]:
    query = select(Session)
    for name, value in filters.items():
        query = query.where(getattr(Session, name) == value)
    async with db_module.AsyncSessionLocal() as session:
        return list((await session.scalars(query)).all())


async def _analyses(**filters) -> list[Analysis]:
    query = select(Analysis)
    for name, value in filters.items():
        query = query.where(getattr(Analysis, name) == value)
    async with db_module.AsyncSessionLocal() as session:
        return list((await session.scalars(query)).all())


async def _count(model, **filters) -> int:
    query = select(func.count()).select_from(model)
    for name, value in filters.items():
        query = query.where(getattr(model, name) == value)
    async with db_module.AsyncSessionLocal() as session:
        return int(await session.scalar(query) or 0)



def _seed_history(rec_id: str) -> None:
    """Накопленная «история» так, как её писал прежний код (несколько прогонов)."""

    async def _run() -> None:
        await init_db()
        async with db_module.AsyncSessionLocal() as session:
            # два быстрых расчёта записи (старое поведение — каждый оставлял строку)
            for order in (1, 2):
                row = Session(
                    id=f"{rec_id}-dip-{order}",
                    recording_id=rec_id,
                    kind="dipoles",
                    job_id=f"{rec_id}-job-dip-{order}",
                    epoch_length_ms=1000.0,
                    freq_band="0.5-2",
                    created_at=_BASE + timedelta(minutes=order),
                )
                session.add(row)
                await session.flush()
                for epoch in range(2):
                    epoch_row = EpochRecord(
                        session_id=row.id, epoch_index=epoch,
                        duration_ms=1000.0, has_artifact=0,
                    )
                    session.add(epoch_row)
                    await session.flush()
                    session.add(Dipole(
                        session_id=row.id, epoch_id=epoch_row.id, time_ms=100.0,
                        mni_x=1.0, mni_y=2.0, mni_z=3.0, gof=0.8,
                    ))
            # уточнения: две версии эпохи 3 и одна эпоха 5 — ключ (запись × эпоха)
            for order, epoch_index in ((1, 3), (2, 3), (3, 5)):
                session.add(Session(
                    id=f"{rec_id}-ref-{order}",
                    recording_id=rec_id,
                    kind="dipole_refine",
                    job_id=f"{rec_id}-job-ref-{order}",
                    epoch_length_ms=500.0,
                    params_json={"epoch_index": epoch_index},
                    created_at=_BASE + timedelta(minutes=10 + order),
                ))
            # два пакета и два отчёта (у отчёта свой analyses)
            for order in (1, 2):
                package = Analysis(
                    recording_id=rec_id, kind="fast_grid", job_id=f"{rec_id}-pkg-{order}",
                    params_sig=f"pkg-{order}",
                    created_at=_BASE + timedelta(minutes=20 + order),
                )
                session.add(package)
                await session.flush()
                session.add(AnalysisBand(
                    analysis_id=package.id, band_key="alpha", state="ok", n_points=1,
                ))
                session.add(DipolePoint(
                    analysis_id=package.id, band_key="alpha", epoch_index=0,
                ))
                report_analysis = Analysis(
                    recording_id=rec_id, kind="fast_grid", job_id=f"{rec_id}-rep-{order}",
                    params_sig=f"rep-{order}",
                    created_at=_BASE + timedelta(minutes=30 + order),
                )
                session.add(report_analysis)
                await session.flush()
                run = ReportRun(
                    recording_id=rec_id, analyses_id=report_analysis.id,
                    params_sig=f"rep-{order}", job_id=f"{rec_id}-rep-{order}",
                    created_at=_BASE + timedelta(minutes=30 + order),
                )
                session.add(run)
                await session.flush()
                session.add(ReportBandSummary(
                    report_run_id=run.id, band_key="alpha", n_points=1,
                ))
            await session.commit()

    asyncio.run(_run())


def test_db_plan_and_apply_keep_one_result_per_key():
    """План БД оставляет последний прогон каждого ключа; дети удалённых уходят.

    План ограничен своей записью (``recording_ids``): tmp-БД общая с другими
    тестами, и уборка «всего мира» сносила бы их строки. Свои строки тест
    убирает за собой — счётчики соседей не ломаются.
    """
    rec_id = "rec-prune-db"
    _seed_history(rec_id)
    try:
        plan = asyncio.run(prune_results._plan_db(recording_ids=[rec_id]))
        assert f"{rec_id}-dip-1" in plan.sessions and f"{rec_id}-dip-2" not in plan.sessions
        # Уточнения: старая версия эпохи 3 — лишняя, эпоха 5 живёт рядом
        assert f"{rec_id}-ref-1" in plan.sessions
        assert f"{rec_id}-ref-2" not in plan.sessions
        assert f"{rec_id}-ref-3" not in plan.sessions
        assert len(plan.reports) == 1 and len(plan.analyses) == 1
        assert len(plan.report_analyses) == 1
        stale_reports = list(plan.reports)
        stale_analyses = plan.report_analyses + plan.analyses

        asyncio.run(prune_results.apply_db(plan))

        async def _check():
            sessions = sorted(row.id for row in await _sessions(recording_id=rec_id))
            assert sessions == sorted([
                f"{rec_id}-dip-2", f"{rec_id}-ref-2", f"{rec_id}-ref-3",
            ])
            # Дети прежнего быстрого расчёта ушли вместе с ним — сирот нет
            assert await _count(EpochRecord, session_id=f"{rec_id}-dip-1") == 0
            assert await _count(Dipole, session_id=f"{rec_id}-dip-1") == 0
            assert await _count(EpochRecord, session_id=f"{rec_id}-dip-2") == 2
            assert await _count(Dipole, session_id=f"{rec_id}-dip-2") == 2
            # analyses: остался последний пакет (с полосой и точкой) и analyses
            # последнего отчёта (своих полос у него нет)
            analyses = {row.job_id: row for row in await _analyses(recording_id=rec_id)}
            assert sorted(analyses) == sorted([f"{rec_id}-pkg-2", f"{rec_id}-rep-2"])
            package = analyses[f"{rec_id}-pkg-2"]
            assert await _count(AnalysisBand, analysis_id=package.id) == 1
            assert await _count(DipolePoint, analysis_id=package.id) == 1
            report_analysis = analyses[f"{rec_id}-rep-2"]
            assert await _count(AnalysisBand, analysis_id=report_analysis.id) == 0
            runs = await _report_runs(recording_id=rec_id)
            assert [run.job_id for run in runs] == [f"{rec_id}-rep-2"]
            assert await _count(ReportBandSummary, report_run_id=runs[0].id) == 1
            # Дети удалённых прогонов/анализов унесены вместе с ними
            for stale in stale_reports:
                assert await _count(ReportBandSummary, report_run_id=stale) == 0
            for stale in stale_analyses:
                assert await _count(AnalysisBand, analysis_id=stale) == 0
                assert await _count(DipolePoint, analysis_id=stale) == 0

        asyncio.run(_check())
    finally:
        asyncio.run(_cleanup(rec_id))


async def _report_runs(**filters) -> list[ReportRun]:
    query = select(ReportRun)
    for name, value in filters.items():
        query = query.where(getattr(ReportRun, name) == value)
    async with db_module.AsyncSessionLocal() as session:
        return list((await session.scalars(query)).all())


async def _cleanup(rec_id: str) -> None:
    """Убирает строки записи теста из общей tmp-БД (соседи не задеты)."""
    await init_db()
    async with db_module.AsyncSessionLocal() as session:
        sessions = list((await session.scalars(
            select(Session.id).where(Session.recording_id == rec_id)
        )).all())
        await results_store._drop_sessions(session, [str(value) for value in sessions])
        reports = list((await session.scalars(
            select(ReportRun.id).where(ReportRun.recording_id == rec_id)
        )).all())
        await results_store._drop_reports(session, [int(value) for value in reports])
        analyses = list((await session.scalars(
            select(Analysis.id).where(Analysis.recording_id == rec_id)
        )).all())
        await results_store._drop_analyses(session, [int(value) for value in analyses])
        await session.commit()

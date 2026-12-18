"""Пересчёт сохранённых результатов записей текущим кодом (правка 18.12.2026).

Что делает
----------
Для каждой записи, у которой в БД есть сохранённый результат вида ``dipoles`` /
``dipole_refine`` / ``dipole_batch`` / ``report``, повторяет расчёт **с теми же
параметрами** и пишет результат штатным путём:

* параметры читаются из того, что уже записано: ``sessions.params_json``
  (быстрый расчёт, уточнение, стадия ``preprocess``), ``analyses`` +
  ``analysis_bands`` (пакет), ``report_band_summaries`` (набор полос отчёта);
* расчёт — те же сервисы, что у задач (`compute_dipole_scan`,
  `refine_dipole_point`, `run_dipole_batch`, `run_report`);
* запись — `results_store.persist_recording_result` (БД) + `job_store.save_record`
  (файл задачи с manifest) — в том же порядке, что у `job_manager`;
* хранение — «один текущий результат на ключ» (18.12.2026): новый прогон
  **заменяет** прежние строки и прежний файл задачи, история не растёт.

Зачем: результаты, посчитанные до исправления кадра координат электродов,
указывают не ту анатомию (облако в мозжечке/стволе) — их надо пересчитать.

Чего в БД нет
-------------
У пакета не сохранены `notch_hz`, параметры кластеризации и пороги КД, у отчёта —
пороги КД: они берутся **по умолчанию конфига/методики** (в плане печатается
строкой `умолчания: …`). Длительность эпохи, полоса фильтра, референс, сетка и
набор полос восстанавливаются из записи как были.

Запуск из каталога ``backend/`` (там `.env` с `DATABASE_URL`/`RESULTS_DIR`)::

    backend/venv/bin/python backend/scripts/recalc_results.py              # план
    backend/venv/bin/python backend/scripts/recalc_results.py --apply      # все виды
    backend/venv/bin/python backend/scripts/recalc_results.py --apply --kinds dipoles,dipole_refine

Без ``--apply`` ничего не считается и не пишется: печатается план и размеры БД /
каталога задач «до». С ``--apply`` в конце — размеры «после» и разница.
"""
import argparse
import asyncio
import logging
import os
import sys
import time
import uuid
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

_BACKEND_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _BACKEND_DIR not in sys.path:  # запуск файлом, а не модулем
    sys.path.insert(0, _BACKEND_DIR)

from sqlalchemy import select  # noqa: E402

from app.core.config import settings  # noqa: E402
from app.models.db import (  # noqa: E402
    Analysis,
    AnalysisBand,
    AsyncSessionLocal,
    ReportBandSummary,
    ReportRun,
    Session,
    init_db,
)
from app.services import job_store, results_store  # noqa: E402
from app.services.dipole_batch import BandSpec, DipoleBatchParams, run_dipole_batch  # noqa: E402
from app.services.dipole_scanner import (  # noqa: E402
    DipoleRefineParams,
    DipoleScanParams,
    compute_dipole_scan,
    refine_dipole_point,
)
from app.services.job_manager import Job  # noqa: E402
from app.services.kd_criteria import kd_meta  # noqa: E402
from app.services.preprocess import PreprocessParams  # noqa: E402
from app.services.recordings import Recording, read_sidecar  # noqa: E402
from app.services.report import ReportParams, report_band_catalog, run_report  # noqa: E402

logger = logging.getLogger("recalc_results")

# Виды результатов, которые пересчитываются (зависят от геометрии электродов).
ALL_KINDS: tuple[str, ...] = ("dipoles", "dipole_refine", "dipole_batch", "report")


@dataclass
class Task:
    """Одна единица пересчёта: вид, запись, параметры и примечания плана."""

    kind: str
    recording_id: str
    filename: str
    params: Any
    note: str = ""
    extra_meta: dict[str, Any] = field(default_factory=dict)


def _mb(size: int) -> str:
    """Размер человекочитаемо (МБ)."""
    return f"{size / (1024 * 1024):.1f} МБ"


def _dir_size(path: str) -> int:
    """Суммарный размер файлов каталога (рекурсивно), байт."""
    total = 0
    for root, _dirs, files in os.walk(path):
        for name in files:
            try:
                total += os.path.getsize(os.path.join(root, name))
            except OSError:
                continue
    return total


def _db_size() -> int:
    """Размер файла БД (SQLite), байт (0 — БД не файл / файла ещё нет)."""
    url = str(settings.database_url)
    if not url.startswith("sqlite"):
        return 0
    path = url.split("///", 1)[-1]
    try:
        return os.path.getsize(path)
    except OSError:
        return 0


def _scan_params(raw: dict[str, Any]) -> DipoleScanParams:
    """``params_json`` быстрого расчёта → ``DipoleScanParams``."""
    band = raw.get("filter_band")
    return DipoleScanParams(
        filter_band=(float(band[0]), float(band[1])) if band else None,
        notch_hz=raw.get("notch_hz"),
        epoch_length_ms=float(raw.get("epoch_length_ms") or 1000.0),
        reference=str(raw.get("reference") or "average"),
        reference_channels=raw.get("reference_channels"),
        grid_mm=float(raw.get("grid_mm") or 7.0),
    )


def _preprocess_params(raw: dict[str, Any] | None) -> PreprocessParams:
    """``params_json`` стадии ``preprocess`` → ``PreprocessParams`` (или дефолт)."""
    if not raw:
        return PreprocessParams()
    known = {
        key: value for key, value in raw.items()
        if key in PreprocessParams.__dataclass_fields__
    }
    if known.get("filter_band") is not None:
        known["filter_band"] = tuple(known["filter_band"])
    try:
        return PreprocessParams(**known)
    except TypeError:
        return PreprocessParams()


def _band_spec(band_key: str, lo: float, hi: float) -> BandSpec:
    """``BandSpec`` по строке ``analysis_bands`` (подпись — как у формы)."""
    catalog = report_band_catalog(settings)
    if band_key in catalog:
        return BandSpec(band_key=band_key, lo_hz=lo, hi_hz=hi, label=band_key)
    if band_key.startswith("custom:"):
        return BandSpec(
            band_key=band_key, lo_hz=lo, hi_hz=hi,
            label=f"{lo:g}–{hi:g} Гц",
        )
    return BandSpec(band_key=band_key, lo_hz=lo, hi_hz=hi, label=band_key)


async def _plan_scan_kinds(session: Any, kinds: Sequence[str]) -> list[Task]:
    """План по ``sessions``: быстрый расчёт (последний на запись) и уточнения (по эпохам)."""
    tasks: list[Task] = []
    if "dipoles" in kinds:
        rows = list((await session.scalars(
            select(Session)
            .where(Session.kind == "dipoles", Session.recording_id.is_not(None))
            .order_by(Session.recording_id, Session.created_at.desc(), Session.id.desc())
        )).all())
        seen: set[str] = set()
        for row in rows:
            recording_id = str(row.recording_id)
            if recording_id in seen:
                continue  # один текущий результат на запись — берём последний
            seen.add(recording_id)
            tasks.append(Task(
                kind="dipoles", recording_id=recording_id, filename=row.filename or "",
                params=_scan_params(dict(row.params_json or {})),
            ))
    if "dipole_refine" in kinds:
        rows = list((await session.scalars(
            select(Session)
            .where(Session.kind == "dipole_refine", Session.recording_id.is_not(None))
            .order_by(Session.recording_id, Session.created_at.desc(), Session.id.desc())
        )).all())
        seen_ref: set[tuple[str, int]] = set()
        for row in rows:
            params = dict(row.params_json or {})
            recording_id = str(row.recording_id)
            epoch = int(params.get("epoch_index", -1))
            if (recording_id, epoch) in seen_ref:
                continue
            seen_ref.add((recording_id, epoch))
            halfwin = float(params.get("halfwin_ms") or 0.0)
            tasks.append(Task(
                kind="dipole_refine", recording_id=recording_id, filename=row.filename or "",
                params=DipoleRefineParams(
                    scan=_scan_params(dict(params.get("scan") or {})),
                    epoch_index=epoch, halfwin_ms=halfwin,
                ),
                extra_meta={"epoch_index": epoch, "halfwin_ms": halfwin},
            ))
    return tasks


async def _plan_batch_and_report(session: Any, kinds: Sequence[str]) -> list[Task]:
    """План по пакету (``analyses``) и автоотчёту (``report_runs``): последний на запись."""
    tasks: list[Task] = []
    referenced = {
        int(value) for value in (await session.scalars(
            select(ReportRun.analyses_id).where(ReportRun.analyses_id.is_not(None))
        )).all() if value is not None
    }
    if "dipole_batch" in kinds:
        rows = list((await session.scalars(
            select(Analysis)
            .where(Analysis.recording_id.is_not(None))
            .order_by(Analysis.recording_id, Analysis.created_at.desc(), Analysis.id.desc())
        )).all())
        seen: set[str] = set()
        for row in rows:
            recording_id = str(row.recording_id)
            if int(row.id) in referenced or recording_id in seen:
                continue  # analyses отчёта — ключ отчёта; берём последний пакет
            seen.add(recording_id)
            bands = list((await session.scalars(
                select(AnalysisBand)
                .where(AnalysisBand.analysis_id == int(row.id))
                .order_by(AnalysisBand.id)
            )).all())
            specs = [
                _band_spec(str(band.band_key), float(band.band_hz_lo or 0.0), float(band.band_hz_hi or 0.0))
                for band in bands if band.band_key
            ]
            if not specs:
                continue  # без полос пакет не пересчитать
            tasks.append(Task(
                kind="dipole_batch", recording_id=recording_id, filename="",
                params=DipoleBatchParams(
                    bands=specs,
                    epoch_length_ms=float(row.epoch_length_ms or 1000.0),
                    reference=str(row.reference or "average"),
                    grid_mm=float(row.grid_mm or 7.0),
                ),
                note="умолчания: notch_hz, cluster_*, kd_*",
            ))
    if "report" in kinds:
        runs = list((await session.scalars(
            select(ReportRun)
            .where(ReportRun.recording_id.is_not(None))
            .order_by(ReportRun.recording_id, ReportRun.created_at.desc(), ReportRun.id.desc())
        )).all())
        seen_report: set[str] = set()
        for run in runs:
            recording_id = str(run.recording_id)
            if recording_id in seen_report:
                continue
            seen_report.add(recording_id)
            bands_rows = list((await session.scalars(
                select(ReportBandSummary)
                .where(ReportBandSummary.report_run_id == int(run.id))
                .order_by(ReportBandSummary.id)
            )).all())
            band_keys: list[str] = []
            for row in bands_rows:
                key = str(row.band_key or "")
                if key and key not in band_keys:
                    band_keys.append(key)
            pre_row = (await session.scalars(
                select(Session)
                .where(Session.recording_id == recording_id, Session.kind == "preprocess")
                .order_by(Session.created_at.desc(), Session.id.desc())
                .limit(1)
            )).first()
            preprocess = _preprocess_params(
                dict(pre_row.params_json or {}) if pre_row is not None else None
            )
            grid_mm = 7.0
            if run.analyses_id is not None:
                analysis = await session.get(Analysis, int(run.analyses_id))
                if analysis is not None and analysis.grid_mm:
                    grid_mm = float(analysis.grid_mm)
            tasks.append(Task(
                kind="report", recording_id=recording_id, filename="",
                params=ReportParams(preprocess=preprocess, grid_mm=grid_mm, band_keys=band_keys),
                note="умолчания: kd_*; чистка — из последней стадии preprocess",
            ))
    return tasks


async def _plan(kinds: Sequence[str]) -> list[Task]:
    """Все задачи пересчёта по сохранённым строкам БД."""
    await init_db()
    async with AsyncSessionLocal() as session:
        tasks = await _plan_scan_kinds(session, kinds)
        tasks += await _plan_batch_and_report(session, kinds)
    return tasks


def _load_recording(task: Task) -> Recording | None:
    """Запись из сайдкара каталога загрузок; ``None`` — нет сайдкара/EDF."""
    upload_dir = os.path.join(settings.upload_dir, task.recording_id)
    sidecar = read_sidecar(upload_dir)
    filename = (sidecar or {}).get("filename") or task.filename
    if not sidecar or not filename:
        return None
    path = os.path.join(upload_dir, str(filename))
    if not os.path.isfile(path):
        return None
    return Recording(
        recording_id=task.recording_id,
        filename=str(filename),
        path=path,
        upload_dir=upload_dir,
        created_at=float(sidecar.get("created_at") or 0.0),
        meta=dict(sidecar.get("meta") or {}),
        digest=sidecar.get("digest"),
        owned=False,
    )


def _compute(task: Task, cfg: Any, recording: Recording) -> dict[str, Any]:
    """Повторяет расчёт тем же сервисом, что и задача."""
    if task.kind == "dipoles":
        return compute_dipole_scan(recording, cfg, task.params)
    if task.kind == "dipole_refine":
        return refine_dipole_point(recording, cfg, task.params)
    if task.kind == "dipole_batch":
        return run_dipole_batch(recording, cfg, task.params)
    if task.kind == "report":
        return run_report(recording, cfg, task.params)
    raise ValueError(f"Неизвестный вид пересчёта: {task.kind}")


def _job_for(task: Task, recording: Recording, result: dict[str, Any]) -> Job:
    """Запись задачи в формате ``job_manager`` (файл задачи + manifest)."""
    job = Job(job_id=str(uuid.uuid4()), kind=task.kind, filename=recording.filename)
    job.started_at = datetime.utcnow()
    meta: dict[str, Any] = {
        "recording_id": recording.recording_id,
        "params_sig": repr(task.params),
        **kd_meta(task.params),
        **task.extra_meta,
    }
    if task.kind == "dipoles":
        meta["epoch_length_ms"] = float(task.params.epoch_length_ms)
    elif task.kind == "dipole_batch":
        meta["bands"] = [band.band_key for band in task.params.bands]
    elif task.kind == "report":
        meta["bands"] = list(task.params.band_keys)
    job.meta = meta
    job.finish(result)
    return job


async def _persist(task: Task, recording: Recording, result: dict[str, Any], job: Job) -> None:
    """Пишет результат штатным путём: БД (`results_store`) и файл задачи (`job_store`)."""
    await results_store.persist_recording_result(
        task.kind, recording, task.params, result, job.job_id,
    )
    job_store.save_record(settings, job.to_record())


def _describe(task: Task) -> str:
    """Короткая подпись параметров задачи для плана."""
    params = task.params
    if task.kind == "dipole_refine":
        scan = params.scan
        return (
            f"эпоха {params.epoch_index}, окно ±{params.halfwin_ms:g} мс, "
            f"сетка {scan.grid_mm:g} мм"
        )
    if task.kind == "dipoles":
        band = (
            f"{params.filter_band[0]:g}–{params.filter_band[1]:g} Гц"
            if params.filter_band else "без фильтра"
        )
        return f"{band}, эпоха {params.epoch_length_ms:g} мс, сетка {params.grid_mm:g} мм"
    if task.kind == "dipole_batch":
        keys = ",".join(band.band_key for band in params.bands)
        tail = f"; {task.note}" if task.note else ""
        return (
            f"полос {len(params.bands)} ({keys}), эпоха {params.epoch_length_ms:g} мс, "
            f"сетка {params.grid_mm:g} мм{tail}"
        )
    keys = ",".join(params.band_keys) or "все полосы"
    tail = f"; {task.note}" if task.note else ""
    return f"полосы {keys}, сетка {params.grid_mm:g} мм{tail}"


async def _run(args: argparse.Namespace) -> int:
    """План → (с ``--apply``) пересчёт → размеры до/после в одном event-loop."""
    kinds = tuple(item.strip() for item in args.kinds.split(",") if item.strip())
    unknown = [kind for kind in kinds if kind not in ALL_KINDS]
    if unknown:
        print(f"Неизвестные виды: {', '.join(unknown)}; допустимы: {', '.join(ALL_KINDS)}")
        return 2
    tasks = await _plan(kinds)
    if args.recording:
        wanted = set(args.recording)
        tasks = [task for task in tasks if task.recording_id in wanted]
    if args.limit > 0:
        tasks = tasks[: args.limit]

    jobs_dir = job_store.jobs_dir(settings)
    db_before, jobs_before = _db_size(), _dir_size(jobs_dir)
    print(f"БД: {settings.database_url} ({_mb(db_before)})")
    print(f"Каталог задач: {jobs_dir} ({_mb(jobs_before)})")
    print("План пересчёта (один текущий результат на ключ — новый прогон заменит прежний):")
    counts: dict[str, int] = {}
    for task in tasks:
        counts[task.kind] = counts.get(task.kind, 0) + 1
        print(f"  {task.kind:14s} {task.recording_id[:8]} {task.filename:34s} {_describe(task)}")
    print("Итого: " + (", ".join(f"{kind} {n}" for kind, n in counts.items()) or "пусто"))
    if not tasks:
        return 0
    if not args.apply:
        print("План (ничего не изменено). Запустите с --apply, чтобы пересчитать.")
        return 0

    started = time.perf_counter()
    done = failed = 0
    for task in tasks:
        recording = _load_recording(task)
        if recording is None:
            print(f"  пропуск {task.kind} {task.recording_id[:8]}: нет EDF или сайдкара")
            failed += 1
            continue
        task.filename = recording.filename
        tick = time.perf_counter()
        try:
            result = await asyncio.to_thread(_compute, task, settings, recording)
            job = _job_for(task, recording, result)
            await _persist(task, recording, result, job)
        except Exception as exc:  # одна запись не должна останавливать прогон
            failed += 1
            print(f"  ОШИБКА {task.kind} {task.recording_id[:8]}: {exc}")
            continue
        done += 1
        print(f"  ok {task.kind:14s} {task.recording_id[:8]} {recording.filename:34s} "
              f"{time.perf_counter() - tick:.1f} с")

    db_after, jobs_after = _db_size(), _dir_size(jobs_dir)
    print(f"Готово: пересчитано {done}, ошибок/пропусков {failed}, {time.perf_counter() - started:.0f} с")
    print(f"БД: {_mb(db_before)} → {_mb(db_after)} ({_signed_kb(db_after - db_before)})")
    print(f"Каталог задач: {_mb(jobs_before)} → {_mb(jobs_after)} ({_signed_kb(jobs_after - jobs_before)})")
    return 0


def _signed_kb(delta: int) -> str:
    """Изменение размера в КБ со знаком."""
    return f"{delta / 1024:+.0f} КБ"


def main(argv: Sequence[str] | None = None) -> int:
    """Разбирает аргументы и запускает пересчёт."""
    parser = argparse.ArgumentParser(
        description="Пересчёт сохранённых результатов записей (быстрый расчёт, уточнения, пакет, отчёт)",
    )
    parser.add_argument(
        "--kinds", default=",".join(ALL_KINDS),
        help=f"виды через запятую (по умолчанию все): {', '.join(ALL_KINDS)}",
    )
    parser.add_argument(
        "--recording", action="append", default=[],
        help="id записи (можно несколько раз) — пересчитать только их",
    )
    parser.add_argument("--limit", type=int, default=0, help="первые N задач (0 — все)")
    parser.add_argument("--apply", action="store_true", help="выполнить пересчёт (иначе — план)")
    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    return asyncio.run(_run(args))


if __name__ == "__main__":
    raise SystemExit(main())

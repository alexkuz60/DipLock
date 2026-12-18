"""Уборка накопленных результатов: оставить по одному текущему на ключ хранения.

С 18.12.2026 БД и файлы задач хранят **последний вариант обработки** записи
(``job_store.retention_key``, ``services/results_store.py``): новый прогон
заменяет прежний. Этот скрипт приводит к тому же виду данные, накопленные до
правки (тогда действовало правило «история, не UPSERT»), и освобождает место на
ВМ облачного сервиса.

Ключи — те же, что у write-API:

* ``sessions`` — вид × запись × объект (стадия ``preprocess``, эпоха
  ``dipole_refine``, канал ``spectrogram``; прочие виды — запись целиком);
* ``analyses`` — последний пакет записи (не занятый отчётом) плюс ``analyses``
  последнего отчёта;
* ``report_runs`` — последний отчёт записи (с его агрегатами и ``analyses``);
* файлы задач — ``job_store.retention_key``: последний успешный результат и
  более новый неудачный, если он есть (то же, что остаётся при обычной записи).

Дети удаляются явно (``results_store._drop_sessions``/``_drop_analyses``/
``_drop_reports`` — единственный владелец правил удаления, DRY): у
``epochs``/``dipoles`` внешние ключи без ``ON DELETE``.

Без ``--apply`` печатает только план. ``--vacuum`` (вместе с ``--apply``) сжимает
файл SQLite после удаления строк. Legacy-сессии ``/analyze`` (``recording_id``
NULL) не трогаются: ключа хранения у них нет.

Запуск:
    backend/venv/bin/python backend/scripts/prune_results.py            # план
    backend/venv/bin/python backend/scripts/prune_results.py --apply    # убрать
"""
import argparse
import asyncio
import logging
import os
import sys
from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Any

_BACKEND_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _BACKEND_DIR not in sys.path:  # запуск файлом, а не модулем
    sys.path.insert(0, _BACKEND_DIR)

from sqlalchemy import select, text  # noqa: E402

from app.core.config import settings  # noqa: E402
from app.models.db import (  # noqa: E402
    Analysis,
    AsyncSessionLocal,
    ReportRun,
    Session,
    engine,
    init_db,
)
from app.services import job_store, results_store  # noqa: E402

logger = logging.getLogger("prune_results")


@dataclass
class DbPlan:
    """Что удалить в БД: id прогонов ``sessions``, ``analyses`` и ``report_runs``."""

    sessions: list[str] = field(default_factory=list)
    reports: list[int] = field(default_factory=list)
    report_analyses: list[int] = field(default_factory=list)
    analyses: list[int] = field(default_factory=list)


def _mb(size: int) -> str:
    """Размер человекочитаемо (МБ)."""
    return f"{size / (1024 * 1024):.1f} МБ"


def plan_job_files(cfg: Any) -> tuple[list[str], list[str]]:
    """``(оставить, удалить)`` файлы задач: один текущий результат на ключ.

    Внутри ключа остаётся последний успешный результат и более новый неудачный
    (если он есть) — ровно то, что оставляет запись ``job_store.save_record``.
    Файлы без ``meta.recording_id`` (сравнение пары, задачи ИИ) не трогаются.
    """
    groups: dict[tuple[str, str, str], list[dict[str, Any]]] = {}
    untouched: list[str] = []
    for record in job_store.load_records(cfg):  # от старых к новым
        key = job_store.retention_key(record)
        job_id = str(record.get("job_id"))
        if key is None:
            untouched.append(job_id)
            continue
        groups.setdefault(key, []).append(record)

    kept: list[str] = list(untouched)
    removed: list[str] = []
    for records in groups.values():
        last_index = len(records) - 1
        last_ok = max(
            (index for index, record in enumerate(records)
             if record.get("status") == "succeeded"),
            default=None,
        )
        keep_indexes = {last_index} | ({last_ok} if last_ok is not None else set())
        for index, record in enumerate(records):
            job_id = str(record.get("job_id"))
            (kept if index in keep_indexes else removed).append(job_id)
    return kept, removed


def apply_job_files(cfg: Any, removed: Sequence[str]) -> int:
    """Удаляет лишние файлы задач; возвращает освобождённые байты."""
    freed = 0
    for job_id in removed:
        path = job_store.job_path(cfg, job_id)
        try:
            freed += os.path.getsize(path)
        except OSError:
            continue
        try:
            os.remove(path)
        except OSError:
            continue
    return freed


async def _plan_db(recording_ids: Sequence[str] | None = None) -> DbPlan:
    """Строит план уборки БД: прежние прогоны ``sessions``/``analyses``/``report_runs``.

    ``recording_ids`` — ограничить план этими записями (тесты, точечная уборка);
    ``None`` — весь DB (обычный запуск скрипта).
    """
    await init_db()
    plan = DbPlan()
    only = list(recording_ids) if recording_ids is not None else None
    async with AsyncSessionLocal() as session:
        # sessions: последний на (запись × вид × объект), списки — новые сверху
        query = select(Session).where(Session.recording_id.is_not(None))
        if only is not None:
            query = query.where(Session.recording_id.in_(only))
        rows = list((await session.scalars(query.order_by(
            Session.recording_id, Session.kind,
            Session.created_at.desc(), Session.id.desc(),
        ))).all())
        seen: set[tuple[str, str, str]] = set()
        for row in rows:
            params = row.params_json or {}
            if row.kind == "dipole_refine":
                obj = str(params.get("epoch_index"))
            elif row.kind == "spectrogram":
                obj = str(params.get("channel") or "")
            else:
                obj = ""
            key = (str(row.recording_id), str(row.kind or ""), obj)
            if key in seen:
                plan.sessions.append(str(row.id))
                continue
            seen.add(key)

        # report_runs: последний на запись (новые сверху)
        report_query = select(ReportRun)
        if only is not None:
            report_query = report_query.where(ReportRun.recording_id.in_(only))
        reports = list((await session.scalars(report_query.order_by(
            ReportRun.recording_id, ReportRun.created_at.desc(), ReportRun.id.desc(),
        ))).all())
        seen_reports: set[str] = set()
        for row in reports:
            recording_id = str(row.recording_id)
            if recording_id in seen_reports:
                plan.reports.append(int(row.id))
                if row.analyses_id is not None:
                    plan.report_analyses.append(int(row.analyses_id))
                continue
            seen_reports.add(recording_id)

        # analyses: последний «свой» (не занятый отчётом) пакет на запись
        referenced = {
            int(value) for value in (await session.scalars(
                select(ReportRun.analyses_id).where(ReportRun.analyses_id.is_not(None))
            )).all() if value is not None
        }
        analyses_query = select(Analysis)
        if only is not None:
            analyses_query = analyses_query.where(Analysis.recording_id.in_(only))
        analyses = list((await session.scalars(analyses_query.order_by(
            Analysis.recording_id, Analysis.created_at.desc(), Analysis.id.desc(),
        ))).all())
        seen_packages: set[str] = set()
        for row in analyses:
            analysis_id = int(row.id)
            if analysis_id in referenced:
                continue  # analyses отчёта — по ключу отчёта
            recording_id = str(row.recording_id)
            if recording_id in seen_packages:
                plan.analyses.append(analysis_id)
                continue
            seen_packages.add(recording_id)
    return plan


async def apply_db(plan: DbPlan) -> None:
    """Выполняет план: удаляет строки (дети — явно, ``results_store`` — владелец правил)."""
    async with AsyncSessionLocal() as session:
        # Правила удаления живут в results_store (DRY): скрипт переиспользует их.
        await results_store._drop_sessions(session, plan.sessions)
        await results_store._drop_reports(session, plan.reports)
        await results_store._drop_analyses(
            session, plan.report_analyses + plan.analyses,
        )
        await session.commit()


async def vacuum_sqlite() -> None:
    """``VACUUM`` для SQLite — возвращает место файлу БД после удаления строк."""
    if not str(settings.database_url).startswith("sqlite"):
        return  # PostgreSQL место возвращает сам (autovacuum)
    async with engine.connect() as connection:
        await connection.execution_options(isolation_level="AUTOCOMMIT")
        await connection.execute(text("VACUUM"))


def _db_size() -> int:
    """Размер файла БД (для SQLite); 0 — БД не файл (PostgreSQL)."""
    url = str(settings.database_url)
    if not url.startswith("sqlite"):
        return 0
    path = url.split("///", 1)[-1]
    try:
        return os.path.getsize(path)
    except OSError:
        return 0


def main(argv: Sequence[str] | None = None) -> int:
    """Разбирает аргументы, печатает план и (с ``--apply``) выполняет уборку."""
    parser = argparse.ArgumentParser(
        description="Один текущий результат на ключ хранения: уборка БД и файлов задач",
    )
    parser.add_argument("--apply", action="store_true", help="выполнить уборку (иначе — план)")
    parser.add_argument("--vacuum", action="store_true", help="VACUUM файла SQLite после уборки")
    parser.add_argument("--no-jobs", action="store_true", help="не трогать файлы задач")
    parser.add_argument("--no-db", action="store_true", help="не трогать БД")
    args = parser.parse_args(argv)

    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    db_size_before = _db_size()

    kept_jobs: list[str] = []
    removed_jobs: list[str] = []
    if not args.no_jobs:
        kept_jobs, removed_jobs = plan_job_files(settings)
    plan = DbPlan()
    if not args.no_db:
        plan = asyncio.run(_plan_db())

    print("Ключ хранения — вид × запись × объект (один текущий результат):")
    if not args.no_jobs:
        print(f"  файлов задач: оставить {len(kept_jobs)}, удалить {len(removed_jobs)}")
    if not args.no_db:
        print(
            f"  строк БД: sessions — {len(plan.sessions)}, "
            f"analyses — {len(plan.analyses) + len(plan.report_analyses)}, "
            f"report_runs — {len(plan.reports)}"
        )
    if not args.apply:
        print("План (ничего не изменено). Запустите с --apply, чтобы выполнить.")
        return 0

    if not args.no_jobs:
        freed_bytes = apply_job_files(settings, removed_jobs)
        print(f"Удалены файлы задач: {len(removed_jobs)} ({_mb(freed_bytes)})")
    if not args.no_db:
        asyncio.run(apply_db(plan))
        print(
            f"Удалены строки БД: sessions {len(plan.sessions)}, "
            f"analyses {len(plan.analyses) + len(plan.report_analyses)}, "
            f"report_runs {len(plan.reports)}"
        )
        if args.vacuum:
            asyncio.run(vacuum_sqlite())
            print(f"VACUUM: БД {_mb(db_size_before)} → {_mb(_db_size())}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

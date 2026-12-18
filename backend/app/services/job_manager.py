"""Менеджер фоновых задач (F7): этапы, прогресс, ограничение параллелизма.

Один долгий HTTP-запрос = весь пайплайн — модель, которая не переживает UI:
нет прогресса, при обрыве соединения результат теряется, параллельность не
ограничена. Здесь задача живёт на сервере:

* ``submit()`` создаёт задачу и возвращает её сразу (HTTP 202 + ``job_id``);
* исполнение — в потоке (``asyncio.to_thread``), event-loop не блокируется;
* **async-воркеры** (``async def``) выполняются прямо в event-loop — так
  сетевое ожидание LLM (Консилиум Т3) не занимает поток;
* ``asyncio.Semaphore`` ограничивает число одновременных тяжёлых расчётов;
* **классы ресурсов** (``resource='mne' | 'llm' | 'asr'``) — отдельные пределы
  параллелизма (docs/rules/consilium.md §8): MNE-расчёт не блокирует LLM и
  наоборот;
* воркер сообщает этап и прогресс колбэком — UI рисует прогресс-бар по этапам;
* шаги расчёта видны в журнале (`services/journal.py`) с ``job_id`` задачи:
  ``job_scope`` ставит контекст вокруг потока, а сервисы пишут замеры сами.

Хранилище — in-memory (история ограничена ``jobs_history_limit``) **плюс** файл
задачи на диске: завершённые задачи пишутся ``services/job_store.py``
(``results_dir/jobs/<job_id>.json``) и поднимаются обратно на старте приложения
(``restore``), поэтому история и ссылки на результат переживают рестарт процесса
(A8, этап 6). Файл задачи — не кэш: он не участвует в ETag/``cache_clear`` и
сносится обходом сирот вместе с кэшами исчезнувшей записи.
"""
import asyncio
import logging
import traceback
import uuid
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Literal

from app.core.config import Settings, settings
from app.schemas.analysis import JOB_STATES, JobState
from app.services import job_store, journal

logger = logging.getLogger(__name__)

# Колбэк прогресса: cb(stage, progress=None, message="")
ProgressCallback = Callable[..., None]


def noop_progress(
    stage: str,
    progress: float | None = None,
    message: str = "",
    epochs_done: int | None = None,
    epochs_total: int | None = None,
) -> None:
    """Заглушка колбэка прогресса: этапы задачи некому показывать.

    Нужна синхронному ``POST /analyze``: он считает полный пайплайн в одном
    запросе, и прогресс-бар рисовать негде. Параметры ``epochs_done``/
    ``epochs_total`` принимаются, чтобы подпись совпадала с колбэком задачи
    (`job_manager`) — сервисы вызывают прогресс единообразно.
    """


# Этапы пайплайна анализа и их «целевой» прогресс (для UI-прогресс-бара)
PIPELINE_STAGES: dict[str, float] = {
    "queued": 0.0,
    "load_edf": 0.10,
    "artifacts": 0.30,
    "filter": 0.40,
    "epochs": 0.50,
    "band_power": 0.58,
    "dipoles": 0.90,
    "localize": 0.97,
    "done": 1.0,
}

# Человекочитаемые подписи этапов (русский UI)
STAGE_TITLES: dict[str, str] = {
    "queued": "В очереди",
    "load_edf": "Чтение EDF",
    "artifacts": "Детекция артефактов",
    "filter": "Частотная фильтрация",
    "epochs": "Нарезка эпох",
    "band_power": "Спектральная мощность",
    "dipoles": "Фитинг диполей",
    "localize": "Локализация (анатомия + Brodmann)",
    # Быстрый расчёт (срез 3.4): спектр по диапазонам и перебор сетки без BEM
    "spectrum": "Спектр (Welch PSD)",
    "topomaps": "Топокарты диапазонов",
    "scan": "Поиск диполей по сетке",
    # Дифференциальный анализ (B9): этапы задачи «Сравнение двух записей»
    "stats": "Статистика различий (кластерный тест MNE)",
    "erds": "TFR/ERDS по событию",
    # eLORETA (остаток B9): пик/ROI распределения одной эпохи
    "eloreta": "eLORETA (пик и ROI эпохи)",
    # Консилиум Т3: этапы задачи раунда советников
    "advisers": "Ответы советников",
    "remarks": "Замечания советников",
    "summary": "Итог консилиума",
    "done": "Готово",
}

# Классы ресурсов фоновых задач (docs/rules/consilium.md §8): каждый со своим
# пределом параллелизма, чтобы сетевое ожидание LLM/ASR не ждало MNE-слот.
ResourceClass = Literal["mne", "llm", "asr"]


class JobCancelledError(Exception):
    """Задача отменена пользователем (3.2).

    Не ошибка: текст пользователю не показывается, поллинг трактует её как
    «отменено» (`shared/lib/jobPolling.ts`). Бросается воркер-потоком из
    ``Job.set_progress`` — так отмена доходит до ``_execute``.
    """


@dataclass
class Job:
    """Состояние одной фоновой задачи."""

    job_id: str
    kind: str
    filename: str | None = None
    status: JobState = "queued"  # queued | running | succeeded | failed
    stage: str = "queued"
    progress: float = 0.0
    message: str = ""
    created_at: datetime = field(default_factory=datetime.utcnow)
    started_at: datetime | None = None
    finished_at: datetime | None = None
    error: str | None = None
    # Хвост traceback (последние кадры) для разворота в UI (N31): текст
    # ошибки говорит «что», traceback — «где». Храним укороченным: полный
    # traceback пайплайна MNE — килобайты, в файл задачи идёт хвост.
    error_traceback: str | None = None
    session_id: str | None = None
    result: dict[str, Any] | None = None
    meta: dict[str, Any] = field(default_factory=dict)
    # Детальный прогресс этапов с эпохами (срез 3.4): «12 из 30 эпох» читается
    # лучше, чем плавающая дробь 0.42 — UI рисует по ним прогресс-бар задачи.
    epochs_done: int = 0
    epochs_total: int = 0
    # Отмена (3.2): воркер-поток остановить нельзя — он идёт в
    # asyncio.to_thread, поэтому отмена кооперативная: флаг читает тик
    # прогресса (set_progress, бросает JobCancelledError) и _execute — до
    # запуска воркера и после его возврата (результат отброшен).
    cancel_requested: bool = field(default=False, repr=False)
    task: asyncio.Task | None = field(default=None, repr=False)
    restored: bool = False
    """true — задача поднята с диска (``job_store``), а не исполнялась этим процессом."""
    # Первый этап после старта: у анализа это чтение EDF, у раунда Консилиума —
    # ожидание ответов советников. Подпись не должна врать про EDF (Т3).
    start_stage: str = field(default="load_edf", repr=False)
    start_message: str = field(default="Чтение EDF и монтаж 10-20", repr=False)

    def mark_started(self) -> None:
        """Переводит задачу в ``running`` (слот семафора получен)."""
        self.status = "running"
        self.started_at = datetime.utcnow()
        self.set_progress(self.start_stage, message=self.start_message)

    def set_progress(
        self,
        stage: str,
        progress: float | None = None,
        message: str = "",
        epochs_done: int | None = None,
        epochs_total: int | None = None,
    ) -> None:
        """Обновляет этап/прогресс. Вызывается из воркер-потока (атомарно по GIL).

        ``epochs_done``/``epochs_total`` — необязательный детальный счётчик эпох:
        воркеры с пакетной обработкой (спектр, перебор сетки) сообщают его, чтобы
        UI показывал прогресс по эпохам, а не только по этапам.
        """
        # Кооперативная отмена (3.2): тик прогресса — место, где воркер-поток
        # узнаёт об отмене; исключение выводит его наружу, а _execute
        # превращает в статус cancelled, а не failed.
        if self.cancel_requested:
            raise JobCancelledError(f"Задача {self.job_id} отменена")
        self.stage = stage
        if epochs_total is not None:
            self.epochs_total = max(0, int(epochs_total))
        if epochs_done is not None:
            self.epochs_done = max(0, int(epochs_done))
        if progress is not None:
            self.progress = max(0.0, min(1.0, float(progress)))
        elif stage in PIPELINE_STAGES:
            self.progress = PIPELINE_STAGES[stage]
        if message:
            self.message = message
        elif stage in STAGE_TITLES:
            self.message = STAGE_TITLES[stage]

    def progress_cb(self) -> ProgressCallback:
        """Колбэк для воркера: ``cb(stage, progress=None, message="", epochs_done=…, epochs_total=…)``."""

        def _cb(
            stage: str,
            progress: float | None = None,
            message: str = "",
            epochs_done: int | None = None,
            epochs_total: int | None = None,
        ) -> None:
            self.set_progress(stage, progress, message, epochs_done, epochs_total)

        return _cb

    def request_cancel(self) -> bool:
        """Просит отменить задачу (3.2): True — отмена принята.

        Идёт ли воркер, остановить нельзя (``asyncio.to_thread``) — флаг читает
        ближайший тик прогресса. Задача в очереди отменяется сразу: слот
        семафора она займёт только на проверку ``_execute``, воркер не
        запускается. Завершённая задача не «отменяется» — False.
        """
        if self.status in ("succeeded", "failed", "cancelled"):
            return False
        self.cancel_requested = True
        if self.status == "queued":
            self.mark_cancelled()
        return True

    def mark_cancelled(self) -> None:
        """Итог отмены: ``cancelled``, результат не публикуется (повтор безопасен)."""
        self.status = "cancelled"
        if self.finished_at is None:
            self.finished_at = datetime.utcnow()
        self.message = "Отменена"

    def finish(self, result: dict[str, Any]) -> None:
        """Успешное завершение: фиксируем результат и прогресс 1.0."""
        self.result = result
        self.session_id = result.get("session_id")
        self.status = "succeeded"
        self.finished_at = datetime.utcnow()
        self.set_progress("done", 1.0, message="Готово")

    def fail(self, error: BaseException) -> None:
        """Провал задачи: сохраняем текст ошибки и хвост traceback для UI (N31)."""
        self.status = "failed"
        self.error = str(error)
        self.error_traceback = traceback.format_exc()[-4000:]
        self.finished_at = datetime.utcnow()
        self.message = f"Ошибка: {error}"

    @property
    def elapsed_sec(self) -> float | None:
        """Длительность выполнения в секундах (None, если ещё не начиналась)."""
        if self.started_at is None:
            return None
        end = self.finished_at or datetime.utcnow()
        return round((end - self.started_at).total_seconds(), 3)

    def as_dict(self) -> dict[str, Any]:
        """Примитивы для сериализации в ``JobStatus`` (без result — он тяжёлый)."""
        return {
            "job_id": self.job_id,
            "kind": self.kind,
            "status": self.status,
            "stage": self.stage,
            "progress": self.progress,
            "message": self.message,
            "epochs_done": self.epochs_done,
            "epochs_total": self.epochs_total,
            "filename": self.filename,
            "session_id": self.session_id,
            "created_at": self.created_at,
            "started_at": self.started_at,
            "finished_at": self.finished_at,
            "elapsed_sec": self.elapsed_sec,
            "error": self.error,
            "error_traceback": self.error_traceback,
        }

    def to_record(self) -> dict[str, Any]:
        """Задача для файла на диске: примитивы + ``meta`` + ``result`` (A8).

        Всё, что нужно, чтобы после рестарта процесса отдать ``GET /jobs/{id}``
        и результат задачи: даты — строками ISO (обратно ``from_record``).
        """

        def iso(value: datetime | None) -> str | None:
            return value.isoformat() if value is not None else None

        return {
            "job_id": self.job_id,
            "kind": self.kind,
            "filename": self.filename,
            "status": self.status,
            "stage": self.stage,
            "progress": self.progress,
            "message": self.message,
            "epochs_done": self.epochs_done,
            "epochs_total": self.epochs_total,
            "created_at": iso(self.created_at),
            "started_at": iso(self.started_at),
            "finished_at": iso(self.finished_at),
            "error": self.error,
            "error_traceback": self.error_traceback,
            "session_id": self.session_id,
            "meta": self.meta,
            "result": self.result,
        }

    @classmethod
    def from_record(cls, record: dict[str, Any]) -> "Job":
        """Восстанавливает задачу из файла (``job_store.load_records``).

        ``restored=True``: задача исполнялась прежним процессом, у неё нет
        ``asyncio.Task``, но статус, ошибка и результат читаются как у живой.
        """

        def moment(key: str, default: datetime | None = None) -> datetime | None:
            raw = record.get(key)
            if not isinstance(raw, str):
                return default
            try:
                return datetime.fromisoformat(raw)
            except ValueError:
                return default

        created_at = moment("created_at") or datetime.utcnow()
        # Состояние из файла задачи сужаем к ``JobState``: повреждённый файл не
        # должен показывать в UI состояние вне контракта API.
        restored_status = str(record.get("status") or "succeeded")
        status: JobState = restored_status if restored_status in JOB_STATES else "succeeded"
        return cls(
            job_id=str(record.get("job_id")),
            kind=str(record.get("kind") or "analyze"),
            filename=record.get("filename"),
            status=status,
            stage=str(record.get("stage") or "done"),
            progress=float(record.get("progress") or 0.0),
            message=str(record.get("message") or ""),
            created_at=created_at,
            started_at=moment("started_at"),
            finished_at=moment("finished_at", created_at),
            error=record.get("error"),
            error_traceback=record.get("error_traceback"),
            session_id=record.get("session_id"),
            result=record.get("result"),
            meta=dict(record.get("meta") or {}),
            epochs_done=int(record.get("epochs_done") or 0),
            epochs_total=int(record.get("epochs_total") or 0),
            restored=True,
        )


class JobManager:
    """Реестр задач с ограничением параллелизма (по классам ресурсов) и историей."""

    def __init__(
        self,
        max_concurrent: int = 2,
        history_limit: int = 50,
        max_concurrent_llm: int = 2,
        max_concurrent_asr: int = 1,
    ) -> None:
        self._max_concurrent = max(1, int(max_concurrent))
        self._history_limit = max(1, int(history_limit))
        self._semaphores: dict[ResourceClass, asyncio.Semaphore] = {
            "mne": asyncio.Semaphore(self._max_concurrent),
            "llm": asyncio.Semaphore(max(1, int(max_concurrent_llm))),
            "asr": asyncio.Semaphore(max(1, int(max_concurrent_asr))),
        }
        self._jobs: dict[str, Job] = {}
        self._order: list[str] = []
        self._tasks: set[asyncio.Task] = set()

    @property
    def max_concurrent(self) -> int:
        """Сколько тяжёлых расчётов может идти одновременно."""
        return self._max_concurrent

    def create(
        self,
        kind: str,
        filename: str | None = None,
        *,
        start_stage: str = "load_edf",
        start_message: str = "Чтение EDF и монтаж 10-20",
        **meta: Any,
    ) -> Job:
        """Регистрирует задачу в состоянии ``queued``."""
        job = Job(
            job_id=str(uuid.uuid4()), kind=kind, filename=filename, meta=dict(meta),
            start_stage=start_stage, start_message=start_message,
        )
        self._jobs[job.job_id] = job
        self._order.append(job.job_id)
        self._trim_history()
        return job

    def submit(
        self,
        kind: str,
        filename: str | None,
        fn: Callable,
        *args: Any,
        resource: ResourceClass = "mne",
        on_success: Callable[..., Any] | None = None,
        on_success_required: bool = False,
        start_stage: str = "load_edf",
        start_message: str = "Чтение EDF и монтаж 10-20",
        **kwargs: Any,
    ) -> Job:
        """Создаёт задачу и запускает её фоном; возвращает сразу (для HTTP 202).

        ``fn`` вызывается как ``fn(progress_cb, *args, **kwargs)``: синхронный
        воркер — в потоке, ``async def`` — прямо в event-loop (сетевое ожидание
        LLM не занимает поток). ``on_success(job, result)`` — async-колбэк после
        воркера (например, запись результата в БД). При ``on_success_required``
        успех объявляется **только после** успешной постобработки: сбой записи
        превращает задачу в ``failed`` (docs/rules/consilium.md §8), а не в
        «успешно, но история потеряна».
        """
        if resource not in self._semaphores:
            raise ValueError(f"Неизвестный класс ресурса задачи: {resource}")
        meta = kwargs.pop("meta", None) or {}
        job = self.create(
            kind, filename, start_stage=start_stage, start_message=start_message, **meta,
        )
        task = asyncio.create_task(self._execute(
            job, fn, *args,
            on_success=on_success, on_success_required=on_success_required,
            resource=resource, **kwargs,
        ))
        job.task = task
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)
        return job

    async def _execute(
        self,
        job: Job,
        fn: Callable,
        *args: Any,
        on_success: Callable[..., Any] | None = None,
        on_success_required: bool = False,
        resource: ResourceClass = "mne",
        **kwargs: Any,
    ) -> Job:
        """Ждёт слот класса ресурса, выполняет воркер, фиксирует итог."""
        async with self._semaphores[resource]:
            if job.cancel_requested or job.status == "cancelled":
                # Отмена в очереди: слот занят только проверкой, воркер не запускается
                job.mark_cancelled()
                logger.info("Задача %s (%s) отменена до запуска", job.job_id, job.kind)
            else:
                job.mark_started()
                # Заглушка типа: в ветках отмены/ошибки результат не читается
                result: dict[str, Any] = {}
                try:
                    # Шаги пайплайна помечаются `job_id` (журнал шагов, этап 5):
                    # `to_thread` копирует контекст, поэтому воркер и сервисы видят
                    # его без передачи параметров. `recording_id` из meta задачи
                    # нужен только аналитической проекции (4.3) — «что посчитано
                    # по записи»; JSONL-строка его не содержит.
                    with journal.job_scope(
                        job.job_id, recording_id=job.meta.get("recording_id"),
                    ):
                        if asyncio.iscoroutinefunction(fn):
                            # Async-воркер (LLM/ASR): сетевое ожидание живёт в
                            # event-loop, поток задачей не занимается.
                            result = await fn(job.progress_cb(), *args, **kwargs)
                        else:
                            result = await asyncio.to_thread(fn, job.progress_cb(), *args, **kwargs)
                except JobCancelledError:
                    job.mark_cancelled()
                    logger.info("Задача %s (%s) отменена пользователем", job.job_id, job.kind)
                except Exception as exc:
                    job.fail(exc)
                    logger.exception("Задача %s (%s) завершилась ошибкой", job.job_id, job.kind)
                else:
                    if job.cancel_requested:
                        # Отмена пришла после последнего тика: воркер успел
                        # дойти до конца, но результат отменённой задачи не
                        # публикуется — и не должен (3.2)
                        job.mark_cancelled()
                        logger.info(
                            "Задача %s (%s) отменена — результат отброшен",
                            job.job_id, job.kind,
                        )
                    elif on_success is not None and on_success_required:
                        # Успех — только после обязательной записи результата
                        # (docs/rules/consilium.md §8): сбой записи превращает
                        # задачу в честную ошибку, а не «успех без истории».
                        try:
                            await on_success(job, result)
                        except Exception as exc:
                            job.fail(exc)
                            logger.exception(
                                "Задача %s (%s): обязательная запись результата не выполнена",
                                job.job_id, job.kind,
                            )
                        else:
                            job.finish(result)
                            logger.info(
                                "Задача %s (%s) выполнена за %.1f с",
                                job.job_id, job.kind, job.elapsed_sec or 0.0,
                            )
                    else:
                        job.finish(result)
                        logger.info(
                            "Задача %s (%s) выполнена за %.1f с",
                            job.job_id, job.kind, job.elapsed_sec or 0.0,
                        )
                        if on_success is not None:
                            try:
                                await on_success(job, result)
                            except Exception:
                                logger.exception("Постобработка задачи %s не выполнена", job.job_id)
        # Итог задачи (успех или ошибка) — на диск: иначе после рестарта процесса
        # история и результат теряются (A8). Запись в потоке (результат бывает на
        # мегабайты, а это event-loop) и **после** освобождения слота семафора:
        # запись файла не должна занимать место параллельного расчёта.
        await asyncio.to_thread(job_store.save_record, settings, job.to_record())
        # Хранение — один текущий результат на ключ: RAM-история держит то же
        # правило (заменённый файл больше не отдаётся и по своему job_id).
        self._forget_replaced(job)
        return job


    def get(self, job_id: str) -> Job | None:
        """Задача по id (или None)."""
        return self._jobs.get(job_id)

    def cancel(self, job_id: str) -> Job | None:
        """Просит отменить задачу (3.2); None — неизвестный id.

        Возвращает задачу с любым текущим статусом: «уже завершена» (409) —
        решение роута, менеджеру важен только факт, что задача известна.
        """
        job = self._jobs.get(job_id)
        if job is None:
            return None
        job.request_cancel()
        return job

    def list_jobs(self, limit: int | None = None) -> list[Job]:
        """Задачи в порядке создания (новые — в конце), последние ``limit`` штук."""
        ids = self._order[-(limit or self._history_limit):]
        return [self._jobs[jid] for jid in ids if jid in self._jobs]

    def restore(self, cfg: Settings | None = None) -> int:
        """Поднимает завершённые задачи с диска; возвращает их число (A8).

        Без этого после рестарта процесса ``GET /jobs`` пуст, а сохранённые
        результаты недостижимы по URL — именно так и было до этапа 6. Задачи,
        уже известные реестру (повторный вызов), не дублируются; битые и чужие
        по версии файлы пропускает ``job_store.load_records``.
        """
        cfg = cfg or settings
        restored = 0
        for record in job_store.load_records(cfg, limit=self._history_limit):
            job = Job.from_record(record)
            if not job.job_id or job.job_id in self._jobs:
                continue
            self._jobs[job.job_id] = job
            self._order.append(job.job_id)
            restored += 1
        if restored:
            logger.info("История задач поднята с диска: %d", restored)
        return restored

    def _trim_history(self) -> None:
        """Удаляет завершённые задачи сверх лимита истории (активные не трогаем)."""
        while len(self._order) > self._history_limit:
            oldest = self._order[0]
            job = self._jobs.get(oldest)
            if job is not None and job.status in ("queued", "running"):
                break
            self._order.pop(0)
            self._jobs.pop(oldest, None)

    def _forget_replaced(self, job: "Job") -> None:
        """Забывает из RAM прежние результаты того же ключа хранения.

        Файлы задач хранят **один текущий результат** на ключ
        (``job_store.retention_key``), и RAM-история обязана держать то же
        правило: иначе заменённый файл продолжал бы отдаваться по своему
        ``job_id`` из памяти до перезапуска процесса. Провалившаяся задача
        прежний успешный результат не вытесняет — как и на диске.
        """
        key = job_store.retention_key({"kind": job.kind, "meta": job.meta})
        if key is None:
            return
        succeeded = job.status == "succeeded"
        for other_id in list(self._order):
            if other_id == job.job_id:
                continue
            other = self._jobs.get(other_id)
            if other is None or other.status in ("queued", "running"):
                continue
            if not succeeded and other.status == "succeeded":
                continue
            if job_store.retention_key({"kind": other.kind, "meta": other.meta}) != key:
                continue
            self._jobs.pop(other_id, None)
            self._order.remove(other_id)

    def clear(self) -> None:
        """Очищает реестр и отменяет задачи (используется в тестах)."""
        for task in list(self._tasks):
            task.cancel()
        self._tasks.clear()
        self._jobs.clear()
        self._order.clear()


job_manager = JobManager(
    max_concurrent=settings.max_concurrent_jobs,
    history_limit=settings.jobs_history_limit,
    max_concurrent_llm=settings.max_concurrent_llm_jobs,
    max_concurrent_asr=settings.max_concurrent_asr_jobs,
)


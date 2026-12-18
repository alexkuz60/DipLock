"""Pydantic-модели ответов DipLock (F4: контракт API вместо «сырых» dict)."""
from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, Field, field_validator

# Статусы фоновой задачи; cancelled — отмена из UI (3.2)
JobState = Literal["queued", "running", "succeeded", "failed", "cancelled"]
# Светофор записи (QC, шаг 2.2/N10): худший из четырёх категорий —
# ровно эти три значения возвращает ``record_qc_status`` (уровни rank).
RecordStatus = Literal["ok", "warn", "bad"]
# Тот же набор значениями: нужен там, где состояние приходит извне типа
# (восстановление задачи из файла `job_store`) и его надо сузить обратно к Literal.
JOB_STATES: tuple[JobState, ...] = ("queued", "running", "succeeded", "failed", "cancelled")


class TrajectoryPoint(BaseModel):
    """Одна точка траектории диполя: время + позиция/ориентация + качество."""

    time_ms: float = Field(description="Время от начала эпохи, мс")
    pos_head: list[float] = Field(description="Позиция в системе координат головы, мм")
    ori_head: list[float] = Field(description="Ориентация диполя (единичный вектор)")
    amplitude_nam: float = Field(description="Амплитуда, нАм")
    gof: float = Field(description="Goodness of fit, 0..1")
    riv: float | None = Field(
        default=None,
        description=(
            "Доля отбелённой невязки (residual variance), in-band ковариация шума: "
            "кросс-полосной фильтр доверия (2.6/N23). GOF между полосами не сравним "
            "(узкая полоса завышает R²), RIV — сравним. `null` — не посчитан"
        ),
    )
    ci_mm: float | None = Field(
        default=None,
        description=(
            "Радиус доверительной области позиции, мм (2.6/N23): `null` — не оценён"
        ),
    )
    khi2: float | None = Field(
        default=None, description="χ² фита (`mne.Dipole.khi2`), если считался",
    )
    nfree: int | None = Field(
        default=None, description="Число степеней свободы фита (`mne.Dipole.nfree`)",
    )
    mni_coords: list[float] | None = Field(default=None, description="Координаты MNI, мм")
    anatomical_structure: str | None = Field(
        default=None,
        description=(
            "Ближайшая анатомическая структура (aparc+aseg — тот же атлас, что у "
            "контуров срезов и быстрого расчёта); null — координат/атласа нет"
        ),
    )
    brodmann_area: str | None = Field(
        default=None,
        description="Ближайшее поле Бродмана объёмного атласа, например BA17-lh",
    )
    structure_distance_mm: float | None = Field(
        default=None,
        description="Расстояние от точки до ближайшей структуры, мм (шаг 1.4)",
    )
    brodmann_distance_mm: float | None = Field(
        default=None,
        description="Расстояние от точки до ближайшего узла поля Бродмана, мм (шаг 1.4)",
    )
    outside_brain: bool | None = Field(
        default=None,
        description=(
            "Точка вне маски мозга brainmask (шаг 1.4): подпись «вне мозга "
            "(~N мм до X)» вместо выдуманной атрибуции; null — маска недоступна"
        ),
    )


class DipoleFit(BaseModel):
    """Результат фитинга одной эпохи: траектория по времени + лучший кадр."""

    epoch_index: int
    n_time_points: int = 0
    trajectory: list[TrajectoryPoint] = Field(default_factory=list)
    best_fit: TrajectoryPoint | None = None
    error: str | None = Field(default=None, description="Ошибка фитинга эпохи (если была)")

    @field_validator("best_fit", mode="before")
    @classmethod
    def _empty_dict_to_none(cls, value: Any) -> Any:
        """Сервис отдаёт ``{}`` при пустой траектории — приводим к ``None``."""
        return None if value in ({}, "", []) else value


class BestFitDipole(BaseModel):
    """Компактный лучший диполь эпохи — для таблицы локализации и БД."""

    epoch_index: int | None = None
    time_ms: float | None = None
    mni_x: float | None = None
    mni_y: float | None = None
    mni_z: float | None = None
    amplitude_nam: float | None = None
    gof: float | None = None
    riv: float | None = Field(
        default=None,
        description="Доля отбелённой невязки (in-band ковариация шума), 2.6/N23",
    )
    ci_mm: float | None = Field(
        default=None, description="Радиус доверительной области позиции, мм (2.6/N23)",
    )
    anatomical_roi: str | None = None
    brodmann_area: str | None = None


class EpochSummary(BaseModel):
    """Одна эпоха нарезки: окно, флаг отбраковки и мощности по диапазонам (F21).

    ``epoch_index`` — номер по порядку в сессии (ключ связи с ``dipoles`` и
    ``best_fit_dipoles``), он же ``epochs.epoch_index`` в БД. ``band_powers``
    пуст у эпох, отброшенных reject-фильтром: их PSD не считался.
    """

    epoch_index: int
    start_time_sec: float = Field(description="Начало эпохи в записи, с")
    duration_ms: float
    has_artifact: bool = Field(description="Эпоха не прошла reject-фильтр (отброшена)")
    band_powers: dict[str, float] = Field(
        default_factory=dict,
        description="Мощности по диапазонам, ключи вида `alpha_power` (пусто у отброшенных)",
    )


# Счётчики артефактов по видам — открытый словарь `artifact_types: dict[str, int]`
# (модель ArtifactTypes удалена: новый детектор не должен ломать контракт)


# Тип артефакта и стадия предподготовки (срез 2.7): те же строки, что в UI
# (`shared/lib/artifacts.ts` и `shared/state/edfParams.ts` STAGE_PARAM_KEYS).
ArtifactKind = Literal[
    "zscore_outlier",
    "peak_to_peak",
    "flat_line",
    "clipping",
    "break",
    "electrode_pop",
    "muscle_emg",
    "line_noise",
    "ocular",
    "ecg",
    "ica_eog",
]
PreprocessStage = Literal["filter", "artifacts", "epochs"]


class ArtifactZoneOut(BaseModel):
    """Зона артефакта для слоёв вьюера: интервал + затронутые каналы.

    Плоская проекция аннотаций MNE: ``onset``/``duration``/``description`` плюс
    каналы, по которым сработал детектор (для тултипа зоны). Каналы могут быть
    пустыми, если детектор не сопоставил аннотацию с конкретным каналом
    (например, ICA находит компоненты, а не каналы).
    """

    kind: ArtifactKind
    onset_sec: float
    duration_sec: float
    channels: list[str] = Field(default_factory=list)


class EpochRejectOut(BaseModel):
    """Отброшенная reject-фильтром эпоха: индекс в нарезке и каналы-виновники.

    Каналы извлекаются из ``epochs.drop_log`` MNE: амплитудный reject именует
    каналы, роняющие эпоху, а служебные записи (``TOO_SHORT``/``NO_DATA``/
    ``USER``) виновниками не считаются — у отсечённого края виновника может не
    быть вовсе (`channels` пуст). UI показывает каналы рамками в треках и
    строкой причины в тултипе эпохи.
    """

    index: int = Field(description="Индекс эпохи в нарезке (порядок событий)")
    channels: list[str] = Field(
        default_factory=list,
        description="Каналы, из-за которых эпоха отброшена (из drop_log MNE)",
    )


class ChannelQcOut(BaseModel):
    """QC-строка канала (шаг 0.4, расширена шагом 2.2): зоны, SNR, мёртвый.

    Считается из зон стадии ``artifacts`` (слияние интервалов, без ``ica_eog``);
    ``snr_db`` — SNR канала (``channel_snr_db``), ``dead`` — константный канал
    (мёртвый до референса, ``find_dead_channels``). Статус «ок/внимание/плохо»
    выводит UI по порогам ``qc_*_share``/``qc_snr_*`` из конфига.
    """

    channel: str
    artifact_sec: float = Field(description="Секунд в зонах артефактов (интервалы слиты)")
    artifact_share: float = Field(description="Доля времени записи в зонах (0..1)")
    by_kind: dict[str, float] = Field(
        default_factory=dict, description="Секунды по типам артефактов (для тултипа)"
    )
    snr_db: float | None = Field(
        default=None, description="SNR канала, дБ (ритмические полосы против шумовой полки)"
    )
    dead: bool = Field(
        default=False, description="Мёртвый канал: константный до референса (отвалившийся электрод)"
    )


class CleanZoneOut(BaseModel):
    """Зона вклада чистки (шаг 2 плана): интервал, где чистка изменила сигнал.

    ``id`` серверный и стабильный между пересчётами (по порядку onset от
    **полного** вклада): UI отменяет зоны по id, поэтому «поехавшие» id
    превращают отмену в лотерею. ``excluded`` — зона отменена в текущей
    конфигурации (вклада в сигнал не даёт, в списке остаётся).
    """

    id: str = Field(description="Серверный id: clean-1, clean-2… по порядку onset")
    onset_sec: float = Field(description="Начало зоны от начала записи, с")
    duration_sec: float = Field(description="Длительность зоны, с")
    channels: list[str] = Field(description="Каналы с заметным вкладом в зону")
    amplitude_uv: float = Field(description="Амплитуда вклада: p95 |diff| по каналам, мкВ")
    excluded: bool = Field(description="Зона отменена (чистка в ней не применена)")


class CleanLineLossOut(BaseModel):
    """L1: остаток наводки одной линии сети до/после чистки, дБ."""

    freq_hz: float
    before_db: float
    after_db: float


class CleanBandLossOut(BaseModel):
    """L3/L4 по одной полосе ``freq_bands``: Δ-спектр и сохранённая дисперсия."""

    name: str = Field(description="Ключ полосы (delta…high_gamma)")
    delta_db: float | None = Field(
        default=None,
        description="L3: интеграл PSD до − после, дБ (>0 — чистка срезала); None — частот не хватило",
    )
    correlation: float | None = Field(
        default=None, description="L4: коherентность до/после по полосе, 0..1"
    )


class CleanLossOut(BaseModel):
    """Метрики потерь чистки для текущей конфигурации (с отменами зон).

    Числа считаются «до/после» уже с учётом ``exclude_zone_ids``: отменил зону
    — метрики изменились, видно цену отмены. ``removed_variance_source`` —
    откуда L5: ``ica_components`` (доля дисперсии удалённых компонент) или
    ``diff`` (доля дисперсии разности — для notch/интерполяции/SSP).
    """

    line_noise: list[CleanLineLossOut] = Field(
        default_factory=list, description="L1: остаток наводки по линиям сети (пусто — notch выключен)"
    )
    bands: list[CleanBandLossOut] = Field(
        default_factory=list, description="L3/L4 по полосам freq_bands"
    )
    removed_variance_percent: float = Field(description="L5: удалённая дисперсия, %")
    removed_variance_source: str = Field(
        description="Источник L5: ica_components | diff"
    )


class CovariancePcOut(BaseModel):
    """Ведущая компонента PCA ковариации: её доля дисперсии и топокарта."""

    index: int = Field(description="Номер компоненты (1 — ведущая, по убыванию λ)")
    variance_percent: float = Field(description="Доля дисперсии этой компоненты, %")
    topomap_png_b64: str | None = Field(
        default=None,
        description=(
            "Топокарта собственного вектора, base64 PNG (RdBu_r, знак якорен "
            "по максимуму |загрузки|); None — позиций монтажа нет или сбой рендера"
        ),
    )


class CovarianceQcSideOut(BaseModel):
    """Числа и картинки QC-слоя ковариации одной стороны — «до» или «после» чистки."""

    eigenvalues_uv2: list[float] = Field(
        description="Собственные значения ковариации каналов, мкВ² (по убыванию)"
    )
    variance_percent: list[float] = Field(
        description="Доля дисперсии по компонентам, % (пусто — нулевая дисперсия)"
    )
    cumulative_percent: list[float] = Field(description="Накопленная доля дисперсии, %")
    effective_rank: int = Field(
        description=(
            "Компонент с λ ≥ covariance_qc_tail_ratio·λ1 — «эффективный ранг»: "
            "видимая проверка, что фит ICA не посчитан на шумовом хвосте"
        ),
    )
    heatmap_png_b64: str | None = Field(
        default=None,
        description="Heatmap корреляций каналов (−1…1), base64 PNG; None — сбой рендера",
    )
    components: list[CovariancePcOut] = Field(
        default_factory=list, description="Ведущие ПК (топокарты, число — из конфига)"
    )


class CovarianceQcOut(BaseModel):
    """QC-слой ковариации для отчёта стадии filter: числа и картинки «до/после» (п.6).

    Диагностика той же конфигурации, что L1/L3/L4/L5 (с отменами зон): heatmap
    корреляций, топокарты ведущих ПК (PC1 с фронтальным максимумом — «моргание»),
    шумовой хвост λ≈0 читается по ``effective_rank``. Картинки — base64 внутри
    отчёта (числа и картинка обязаны быть одного пересчёта).
    """

    channels: list[str] = Field(description="Каналы, по которым считалась ковариация")
    before: CovarianceQcSideOut
    after: CovarianceQcSideOut
    tail_ratio: float = Field(
        description="Порог шумового хвоста effective_rank, доля от λ1 (из конфига)"
    )
    warnings: list[str] = Field(
        default_factory=list, description="Что не построилось и почему (тексты для UI)"
    )


class CleanReportOut(BaseModel):
    """Отчёт очистки сигнала (стадия ``filter``, этап 4): что сделано и «до/после».

    Одно число амплитуды (p95 |x| по монтажу, мкВ) до и после — минимальная
    оценка «стало ли лучше» без полного отчёта спектральных метрик (L5-lite);
    ``zones`` и ``loss`` — полный срез 2 плана (зоны вклада + L1/L3/L4/L5).
    """

    method: str = Field(default="none", description="Метод очистки: none | ica | ssp")
    notch_harmonics: int = Field(default=0, description="Сколько гармоник notch применено")
    interpolated_channels: list[str] = Field(
        default_factory=list, description="Интерполированные bad-каналы",
    )
    n_components_removed: int = Field(
        default=0, description="Удалено компонент ICA (ica.apply)",
    )
    removed_components: list[int] = Field(
        default_factory=list, description="Индексы удалённых компонент ICA",
    )
    n_projectors: int = Field(default=0, description="Применено SSP-проекторов")
    amplitude_p95_uv_before: float | None = Field(
        default=None, description="p95 |x| по монтажу до очистки, мкВ",
    )
    amplitude_p95_uv_after: float | None = Field(
        default=None, description="p95 |x| по монтажу после очистки, мкВ",
    )
    warnings: list[str] = Field(
        default_factory=list, description="Что не применилось и почему (тексты для UI)",
    )
    zones: list[CleanZoneOut] = Field(
        default_factory=list,
        description="Зоны вклада чистки (id стабильны, excluded — отменена)",
    )
    loss: CleanLossOut | None = Field(
        default=None, description="Метрики потерь L1/L3/L4/L5 (null — очистки не было)"
    )
    covariance: CovarianceQcOut | None = Field(
        default=None,
        description=(
            "QC-слой ковариации: λ, % дисперсии, heatmap корреляций и топокарты ПК "
            "«до/после» (null — очистки не было)"
        ),
    )
    iclabel_labels: list[str] | None = Field(
        default=None,
        description=(
            "Вторая разметка ICA (ICLabel): класс модели на каждый компонент "
            "(null — не считалась, причина в warnings)"
        ),
    )
    iclabel_probabilities: list[float] | None = Field(
        default=None,
        description="Вероятность метки ICLabel по компонентам (0…1)",
    )
    iclabel_recommended: list[int] = Field(
        default_factory=list,
        description=(
            "Компоненты, которые ICLabel рекомендует удалить "
            "(классы eye/heart, proba ≥ 0.5); advisory — на ica.apply не влияет"
        ),
    )


class FilterResponseOut(BaseModel):
    """АЧХ применяемого фильтра (`GET /filter-response`, шаг 2.5, N11–N14).

    Кривая — фактический отклик живого конвейера
    (`services/filter_design.filter_response`): единичный импульс проходит те же
    `raw.filter` + `raw.notch_filter` (с гармониками — N13), поэтому график
    показывает ровно то, что получает расчёт, а не «приблизительно по формулам».
    """

    freqs_hz: list[float] = Field(description="Сетка частот, Гц (0…Nyquist)")
    gain_db: list[float] = Field(
        description="Усиление фильтра, дБ (0 — полоса пропускания)",
    )
    method: str = Field(description="Метод полосового фильтра: none | fir | iir")
    band_hz: list[float] | None = Field(
        default=None, description="Полоса пропускания [l, h], Гц; None — только notch",
    )
    l_trans_bandwidth_hz: float | None = Field(
        default=None, description="Нижняя переходная полоса FIR, Гц (N11, явное число)",
    )
    h_trans_bandwidth_hz: float | None = Field(
        default=None, description="Верхняя переходная полоса FIR, Гц",
    )
    filter_length_sec: float | None = Field(
        default=None, description="Длина FIR-ядра, с (None для IIR и без полосы)",
    )
    edge_buffer_sec: float = Field(
        default=0.0, description="Краевой буфер записи ±, с (N12, эпохи у краёв — BAD_edge)",
    )
    notch_freqs: list[float] = Field(
        default_factory=list, description="Частоты notch с гармониками (N13)",
    )
    sfreq: float = Field(description="Частота дискретизации расчёта, Гц")


class MainsOut(BaseModel):
    """Сигнал сетевого фона (`GET /recordings/{id}/mains`, Части 1 §7, L1).

    Два числа и одна трасса отвечают на два вопроса: есть ли сетевая наводка
    в записи вообще (`level_db` — уровень линий над локальным фоном PSD, дБ)
    и что именно вырезает notch-цепочка (`trace_uv` — ``x − notch(x)``,
    среднее по каналам, до полосового фильтра). Подробности — докстринг
    `services/mains.py`.
    """

    freqs_hz: list[float] = Field(
        description="Частоты notch-цепочки: основная + гармоники (N13), Гц",
    )
    level_db: list[float] = Field(
        description="L1: уровень линии над фоном PSD, дБ (по freqs_hz)",
    )
    trace_times_sec: list[float] = Field(
        description="Время трассы вырезанной компоненты, с (фактическое окно)",
    )
    trace_uv: list[float] = Field(
        description="Вырезанная компонента, мкВ (среднее по каналам)",
    )
    removed_rms_uv: float = Field(
        description="RMS вырезанного за окно, мкВ — «сколько силы ушло»",
    )
    channel: str = Field(
        description="Канал трассы: автоматически самый наведённый (макс. RMS)",
    )
    start_sec: float = Field(description="Начало фактического окна, с (после обрезки краёв)")
    duration_sec: float = Field(description="Длина фактического окна, с")
    notch_hz: float = Field(description="Основная частота notch запроса, Гц")
    notch_harmonics: int = Field(description="Число гармоник в цепочке (0…4)")
    sfreq: float = Field(description="Частота дискретизации записи, Гц")


class HeartRateOut(BaseModel):
    """Ряд ЧСС, извлечённый из ЭЭГ (слот стадии ``artifacts``).

    Отдельного ECG-канала в записях нет: сердечный ритм ищется по височным
    отведениям (T7/T8, единый детектор ``services/cardio.py``). Окно →
    медианный RR → уд/мин; ``bpm[i] = null`` — окно без достаточного числа RR
    (разрыв линии на треке), а не нулевая ЧСС.
    """

    times_sec: list[float] = Field(description="Начала окон ряда, с (шаг hr_step_sec)")
    bpm: list[float | None] = Field(
        default_factory=list, description="ЧСС по окну, уд/мин (null — окно без данных)",
    )
    median_bpm: float | None = Field(
        default=None, description="Медиана ЧСС за запись, уд/мин (null — данных нет)",
    )
    n_beats: int = Field(default=0, description="Число найденных QRS-пиков (объединение каналов)")
    coverage_percent: float = Field(default=0.0, description="Доля окон ряда с данными, %")
    channels: list[str] = Field(
        default_factory=list, description="Височные каналы с подтверждённым ритмом",
    )


class PreprocessResult(BaseModel):
    """Результат задачи предподготовки записи (стадия ``preprocess``).

    Стадии раздельные (``filter`` / ``artifacts`` / ``epochs``): каждая считает
    свой слот и не обесценивает результаты других. В ответе заполняются только
    поля, относящиеся к запрошенной стадии, остальные остаются пустыми.

    Треки приходят из ``GET /recordings/{id}/signals`` и здесь не дублируются —
    это десятки тысяч точек на канал (docs/ui.md §8).
    """

    recording_id: str
    stage: PreprocessStage

    # Стадия `filter`: какие параметры фильтра/референса зафиксированы
    channels: list[str] = Field(default_factory=list, description="Каналы после монтажа 10-20")
    band_hz: list[float] | None = Field(
        default=None, description="Полоса пропускания после предподготовки, Гц (None — без фильтра)"
    )
    notch_hz: float | None = Field(default=None, description="Частота notch-фильтра, Гц (None — выключен)")
    reference: str = Field(default="average", description="Референс: average | custom")
    # Паспорт фильтра (шаг 2.5, N11/N12): метод и цена фильтрации — UI показывает
    # их в блоке «Фильтр и референс» и в подписи вьюера (N14 — треки без фильтра)
    filter_method: str = Field(
        default="none", description="Метод полосового фильтра: none | fir | iir",
    )
    filter_length_sec: float | None = Field(
        default=None, description="Длина FIR-ядра, с (None для IIR и без фильтра)",
    )
    edge_buffer_sec: float = Field(
        default=0.0,
        description="Краевой буфер записи ±, с (эпохи у краёв — BAD_edge, N12)",
    )
    sfreq: float = 0.0
    duration_sec: float = 0.0

    # Стадия `artifacts`: зоны для слоёв вьюера (срез 2.6)
    artifacts: list[ArtifactZoneOut] = Field(default_factory=list)
    heart_rate: HeartRateOut | None = Field(
        default=None,
        description="Ряд ЧСС из височных отведений для трека пульса (null — ритм не извлечён)",
    )
    artifact_types: dict[str, int] = Field(
        default_factory=dict,
        description="Счётчики зон по видам артефактов (ключи — `ArtifactKind`)",
    )
    ica_applied: bool = False
    channel_qc: list[ChannelQcOut] = Field(
        default_factory=list,
        description="QC-сводка по каналам: доля времени в зонах (иконки состояния вьюера)",
    )
    qc_warn_share: float = Field(
        default=0.05, description="Порог «внимание» для доли времени в артефактах"
    )
    qc_bad_share: float = Field(
        default=0.20, description="Порог «плохо» для доли времени в артефактах"
    )

    # Числа QC (этап «числа QC»): приходят со стадией `artifacts`
    good_data_percent: float = Field(
        default=100.0,
        description="Доля чистых данных, % (100 минус средняя доля времени в зонах)",
    )
    artifact_share_by_kind: dict[str, float] = Field(
        default_factory=dict, description="Средняя по каналам доля времени в зонах по видам",
    )
    line_noise_level: float | None = Field(
        default=None, description="Уровень сетевого шума: пик 50/60 Гц к фону (≥1)",
    )
    bad_channels: list[str] = Field(
        default_factory=list, description="Авто-список плохих каналов (для интерполяции)",
    )
    # QC-светофор записи (шаг 2.2/N10): SNR, мёртвые каналы и вердикт по категориям
    snr_db_median: float | None = Field(
        default=None, description="Медиана SNR по каналам, дБ (channel_snr_db)",
    )
    dead_channels: list[str] = Field(
        default_factory=list,
        description="Мёртвые каналы (константные до референса), не исправленные интерполяцией",
    )
    record_status: RecordStatus = Field(
        default="ok", description="Светофор записи: ok | warn | bad (худший из категорий)",
    )
    record_status_reasons: list[str] = Field(
        default_factory=list, description="Причины вердикта светофора (тултип пилюли UI)",
    )
    qc_snr_warn_db: float = Field(
        default=10.0, description="Порог SNR «внимание» для иконок каналов, дБ",
    )
    qc_snr_bad_db: float = Field(
        default=5.0, description="Порог SNR «плохо» для иконок каналов, дБ",
    )
    # Очистка (этап 4): заполняется стадией `filter`, когда заданы опции очистки
    clean: CleanReportOut | None = None

    # Стадия `epochs`: сетка эпох и отброшенные reject-фильтром
    epoch_length_ms: float = 0.0
    # Событийный режим нарезки (N2, шаг 2.7): окна вокруг событий записи
    epoch_mode: str = Field(
        default="fixed", description="Режим нарезки: fixed (фиксированная длина) | events (по событиям)"
    )
    event_id: str | None = Field(
        default=None, description="Описание события нарезки (режим events); None — фиксированный режим"
    )
    epoch_pre_ms: float = Field(
        default=0.0, description="Окно до события, мс (режим events); вместе с post задаёт длину эпохи"
    )
    epoch_post_ms: float = Field(
        default=0.0, description="Окно после события, мс (режим events)"
    )
    epoch_starts_sec: list[float] | None = Field(
        default=None,
        description=(
            "Начала окон эпох от начала записи, с (событийный режим: сетка нерегулярная). "
            "None — регулярная сетка по epoch_length_ms"
        ),
    )
    n_epochs_total: int = 0
    n_epochs_used: int = 0
    rejected_epochs: list[int] = Field(
        default_factory=list, description="Индексы эпох, отброшенных аннотациями BAD_"
    )
    rejected_epoch_channels: list[EpochRejectOut] = Field(
        default_factory=list,
        description="Отброшенные эпохи с каналами-виновниками (причины блокировки в UI)",
    )

    warnings: list[str] = Field(default_factory=list)
    duration_sec_calc: float = Field(default=0.0, description="Длительность расчёта, сек")


class EvokedResult(BaseModel):
    """Результат задачи ERP-усреднения (``kind='evoked'``, шаг 2.7).

    Усреднённая волна по каналам вокруг момента события: стимул → эпоха →
    усреднение (`audit_strategy.md`: «стимул → эпоха → усреднение → карта»;
    карта по Evoked — отдельная задача). Данные — в µV, ось времени — секунды
    от события (``t=0``). Главные числа: ``n_used`` из ``n_total`` и
    ``rejected_epochs`` — сколько событий реально вошло в среднее.
    """

    recording_id: str
    event_id: str = Field(description="Описание события, по которому усредняли")
    tmin: float = Field(description="Начало окна эпохи от события, с (обычно < 0)")
    tmax: float = Field(description="Конец окна эпохи от события, с")
    sfreq: float
    times: list[float] = Field(description="Ось времени, с от события (t=0 — момент события)")
    channels: list[str]
    data_uv: list[list[float]] = Field(
        description="Усреднённая волна [канал][время], µV"
    )
    baseline: list[float] | None = Field(
        default=None,
        description="Окно baseline-коррекции [start, end], с от события; None — без коррекции",
    )
    n_total: int = Field(description="Всего событий выбранного описания в записи")
    n_used: int = Field(description="Вошло в усреднение (после отбраковки BAD_)")
    rejected_epochs: list[int] = Field(
        default_factory=list,
        description="Индексы событий, отброшенных BAD_, в порядке событий",
    )
    warnings: list[str] = Field(default_factory=list)
    duration_sec_calc: float = 0.0


class ChannelMixOut(BaseModel):
    """Виртуальный канал записи: микс каналов группы (срез 5+).

    Раздел «ЭЭГ» считает спектрограмму по одному каналу, а смотреть по 18
    электродам — 18 задач; микс отвечает на вопрос «что в этой области/полушарии».
    Состав приходит из паспорта записи, чтобы UI не повторял разбор имён 10-20
    (`services/channel_mix.py` — единственный источник правил группировки).
    """

    id: str = Field(description="Идентификатор канала для формы расчёта (mix:frontal)")
    label: str = Field(description="Русская подпись для списка каналов («Лобные»)")
    group: str = Field(description="Код группы: all | left | right | frontal | …")
    channels: list[str] = Field(
        default_factory=list, description="Каналы записи, попавшие в микс (порядок монтажа)"
    )


class RecordingEvent(BaseModel):
    """Событие записи: аннотация EDF+ или маркер стим-канала (N2, шаг 2.7).

    Оба источника сведены к аннотациям (`services/edf_events.py`): у стим-канала
    описание — ``STIM/<код>`` и ``source='stim'``; у аннотации файла — текст TAL
    и ``source='annotation'``. ``BAD_``-аннотации событиями не считаются.
    """

    onset: float = Field(description="Время события от начала записи, с")
    duration: float = Field(
        default=0.0, description="Длительность, с (0 — точечное событие/маркер)"
    )
    description: str = Field(description="Описание события: «STIM/5», «Sound/On» …")
    source: Literal["annotation", "stim"] = Field(
        description="Источник: аннотация EDF+ или маркер стим-канала"
    )


class RecordingMeta(BaseModel):
    """Паспорт загруженной для просмотра записи EDF (просмотр ≠ обработка)."""

    recording_id: str
    filename: str
    patient_alias: str | None = Field(
        default=None,
        description=(
            "Псевдоним вместо PHI заголовка EDF (4.4): имя пациента/техник "
            "заменены при загрузке, исходные значения не хранятся. "
            "None — запись загружена до шага 4.4"
        ),
    )
    n_channels: int = Field(description="Число каналов в файле")
    channels: list[str] = Field(
        default_factory=list,
        description="Каналы, сопоставленные с монтажом 10-20 (в порядке монтажа)",
    )
    mixes: list[ChannelMixOut] = Field(
        default_factory=list,
        description=(
            "Виртуальные каналы «ЭЭГ» (миксы групп). Пустые группы не предлагаются: "
            "в записи нет таких электродов"
        ),
    )
    unmatched_channels: list[str] = Field(
        default_factory=list, description="Каналы файла, не вошедшие в монтаж 10-20"
    )
    sfreq: float = Field(description="Частота дискретизации, Гц")
    duration_sec: float
    units_autoscaled: bool = Field(
        description="Применён авто-пересчёт единиц (файл без physical dimension)"
    )
    edf_units: str | None = Field(
        default=None, description="Явные единицы из EDF_UNITS; None = автоопределение"
    )
    warnings: list[str] = Field(default_factory=list)
    created_at: datetime = Field(
        description="Время сессии просмотра; при повторной загрузке того же файла освежается"
    )
    deduplicated: bool = Field(
        default=False,
        description=(
            "Файл уже был загружен ранее: открыта существующая запись, копия не создана. "
            "Заполняется только ответом POST /recordings"
        ),
    )
    events: list[RecordingEvent] = Field(
        default_factory=list,
        description=(
            "События записи (аннотации EDF+ и маркеры стим-каналов) по возрастанию "
            "времени; без BAD_ (это отбраковка, а не события). Лимит — cap паспорта"
        ),
    )
    event_counts: dict[str, int] = Field(
        default_factory=dict,
        description="Число событий по описаниям (источник селектов нарезки/ERP в UI)",
    )


class RecordingSignalsHeader(BaseModel):
    """Заголовок бинарного ответа ``GET /recordings/{id}/signals``.

    Ответ — не JSON, а компактный контейнер float32 (иначе 64k точек × 18
    каналов не влезают в разумный payload):

    ``magic 'DPS1'`` | ``uint32 LE len(header)`` | ``header`` (JSON UTF-8) |
    ``payload`` float32 LE, channel-major: для каждого канала из ``channels``
    сначала ``min`` (только при ``decimated``), затем ``max``.

    Минимумы и максимумы считаются по временным корзинам (огибающая), поэтому
    пики артефактов не теряются при прореживании — это требование вьюера
    (docs/ui.md §8). При ``decimated=false`` каждая корзина содержит один
    отсчёт и ``min`` не передаётся: ``min == max``.

    ``layer`` — слой видимости вьюера (шаг 2 плана): ``raw`` (сырая пирамида,
    N14) | ``cleaned`` (подготовленный сигнал расчётов) | ``diff`` (вклад
    очистки: без очистки − с очисткой). Старые кэшированные ответы поля не
    содержат — клиент читает его как ``raw``.
    """

    recording_id: str
    level: int = Field(description="Уровень пирамиды (множитель зума ×1…×16)")
    layer: Literal["raw", "cleaned", "diff", "band"] = Field(
        default="raw",
        description=(
            "Слой видимости: raw (сырая пирамида) | cleaned (сигнал расчётов) | "
            "diff (вклад очистки) | band (персист подготовленного массива по band_key, фаза B)"
        ),
    )
    channels: list[str] = Field(description="Каналы в порядке отрисовки (как в паспорте записи)")
    sfreq: float = Field(description="Частота дискретизации огибающей, Гц")
    duration_sec: float
    n_points: int = Field(description="Точек на канал (по одной корзине)")
    decimated: bool = Field(description="true — корзинное усреднение min/max")
    arrays_per_channel: int = Field(description="1 = только max, 2 = min и max")
    dtype: Literal["float32"] = "float32"
    byte_order: Literal["little"] = "little"
    layout: Literal["channel-major"] = "channel-major"


class SpectrogramGridHeader(BaseModel):
    """Заголовок бинарного ответа ``GET /recordings/{id}/spectrogram/{job}/grid.bin``.

    Спектрограмма — **сетка чисел**, а не картинка: клиент рисует её сам (палитра,
    окно дБ и сглаживание — параметры просмотра, а не расчёта). Container:

    ``magic 'DPS2'`` | ``uint32 LE len(header)`` | ``header`` (JSON UTF-8) |
    ``payload`` float32 LE, frequency-major: для каждой частоты из ``freqs``
    подряд идут значения по временам из ``times``.

    Значения — уровень в дБ (20·lg амплитуды, мкВ), шкала привязана к ``db_max``
    и ``db_min`` (потолок и пол) — они же нужны клиенту, чтобы перевести окно
    отображения в цвета.
    """

    recording_id: str
    channel: str = Field(description="Канал, по которому посчитана спектрограмма")
    window_ms: float = Field(description="Длина окна STFT, мс")
    overlap_pct: float = Field(description="Перекрытие окон, %")
    fmax_hz: float = Field(description="Верхняя частота сетки, Гц")
    sfreq: float = Field(description="Частота дискретизации сигнала, Гц")
    n_fft: int = Field(description="Длина окна FFT, отсчётов")
    n_freqs: int = Field(description="Строк сетки (частоты)")
    n_times: int = Field(description="Столбцов сетки (времена)")
    db_min: float = Field(description="Пол шкалы, дБ (шум вне сигнала)")
    db_max: float = Field(description="Потолок шкалы, дБ (99.9-й процентиль)")
    dtype: Literal["float32"] = "float32"
    byte_order: Literal["little"] = "little"
    layout: Literal["frequency-major"] = "frequency-major"


class PipelineInfo(BaseModel):
    """Провенанс результата: чем и с какими параметрами посчитано (F16)."""

    app_version: str
    mne_version: str
    numpy_version: str
    python_version: str
    epoch_length_ms: float
    freq_band: str
    single_freq: float | None = None
    dipole_fit_decim: int
    dipole_fit_max_epochs: int
    z_threshold: float
    pp_threshold_uv: float
    ica_requested: bool = False
    ica_applied: bool = Field(default=False, description="ICA реально применена (нужны EOG-каналы)")
    edf_units: str | None = Field(default=None, description="None = автоопределение единиц")
    duration_sec: float = Field(default=0.0, description="Длительность расчёта, сек")
    created_at: datetime = Field(default_factory=datetime.utcnow)


class SurfaceRef(BaseModel):
    """Ссылка на статический меш (F6): тяжёлые данные не вкладываются в ответ."""

    version: str = Field(description="Версия ассета (для кэша/ETag)")
    url: str = Field(description="GET-эндпоинт меша fsaverage")
    brodmann_url: str = Field(description="GET-эндпоинт индексов вершин полей Бродмана")


class HemiMesh(BaseModel):
    """Меш одного полушария (децимированный для frontend)."""

    vertices: list[list[float]]
    faces: list[list[int]]
    vertex_count: int
    face_count: int


class SurfaceOut(BaseModel):
    """GET /api/v1/surface — меш fsaverage без тяжёлых BA-индексов."""

    version: str
    lh: HemiMesh
    rh: HemiMesh
    n_brodmann_areas: int = 0
    brodmann_url: str = ""


class BrodmannAreaOut(BaseModel):
    """Индексы вершин одного поля Бродмана."""

    name: str
    hemi: str
    vertices: list[int]
    n_vertices: int


class BrodmannIndexOut(BaseModel):
    """GET /api/v1/surface/brodmann — все поля Бродмана (тяжёлый ассет)."""

    version: str
    areas: dict[str, BrodmannAreaOut]


class BrodmannLabelsOut(BaseModel):
    """GET /api/v1/brodmann-labels — только имена меток (лёгкий ответ для UI)."""

    brodmann_areas: list[str]
    count: int
    version: str


class MriPlaneOut(BaseModel):
    """Плоскость срезов МРТ: ось наведения, диапазон значений и число срезов."""

    axis: str = Field(description="Ось MNI, по которой наводится срез (x/y/z)")
    range_mm: list[float] = Field(description="Диапазон значений среза, мм")
    count: int = Field(description="Число срезов на сетке тома")


class MriSliceRef(BaseModel):
    """Ссылка на срезы МРТ (для ``/meta``): считается без сборки тома, O(1)."""

    version: str = Field(description="Версия ассета — для кэша картинок и ETag")
    slice_url: str = Field(description="Базовый URL срезов: ``/slice/{plane}/{mm}.png``")
    mip_url: str = Field(
        description="Базовый URL glass-brain MIP (статичный вид мозга целиком): ``/mip/{plane}.png``"
    )
    spacing_mm: float = Field(description="Шаг сетки срезов, мм")


class MipOutlineOut(BaseModel):
    """Контур силуэта коры — внешние границы мозга на проекциях (мм MNI)."""

    version: str = Field(description="Версия ассета `silhouette` — для ETag")
    outlines: dict[str, list[list[list[float]]]] = Field(
        description=(
            "Замкнутые контуры силуэта по плоскостям (axial/sagittal/coronal): "
            "мм MNI по осям плоскости, как в контурах среза; источник — "
            "корковая поверхность fsaverage `*.pial`"
        )
    )


class MriVolumeRef(BaseModel):
    """Ссылка на тома fsaverage «как есть» (3.5/N33).

    Сервер отдаёт файлы без перекодирования (белый список имён, ETag по
    отпечатку файлов); ``affine`` — матрица ``T1.mgz`` (воксель → мировые
    координаты тома) — граница пространств клиента (`brain3d.ts`): мм MNI и
    мировые мм fsaverage совпадают, но конвертация остаётся явной.
    """

    version: str = Field(description="Отпечаток файлов томов — ETag и `?v=` в URL")
    url: str = Field(description="Базовый URL томов: ``{url}/{имя}`` (белый список имён)")
    names: list[str] = Field(description="Имена из белого списка: T1.mgz, seghead.mgz, …")
    affine: list[list[float]] | None = Field(
        default=None,
        description=(
            "Affine T1.mgz 4×4 (воксель → мировые координаты тома); "
            "`null` — том недоступен, UI не рисует 3D-вид"
        ),
    )


class MriSlicesOut(BaseModel):
    """GET /api/v1/surface/mri — метаданные срезов МРТ (T1) на MNI-сетке."""

    version: str
    encoding: str = Field(description="Формат картинки среза (png-gray8-alpha)")
    spacing_mm: float
    bounds: dict[str, list[float]] = Field(description="Границы тома по осям MNI, мм")
    intensity_window: list[float] = Field(
        description="Окно яркости: перцентили внутри маски мозга, в единицах тома"
    )
    planes: dict[str, MriPlaneOut] = Field(description="Плоскости: axial/sagittal/coronal")
    slice_url: str


class ContourShapeOut(BaseModel):
    """Контур одной метки на срезе: полигоны в мм MNI по осям плоскости."""

    id: str = Field(description="Идентификатор метки: имя структуры атласа или поле (`BA17-lh`)")
    name: str = Field(description="Короткое имя метки как в атласе (без перевода)")
    label: str = Field(description="Подпись для UI (русская, где есть перевод)")
    hulls: list[list[list[float]]] = Field(
        description=(
            "Замкнутые полигоны [горизонталь_мм, вертикаль_мм] среза; "
            "дырки — отдельные полигоны, заливка по правилу even-odd"
        )
    )
    area_mm2: float = Field(description="Площадь главного (внешнего) полигона, мм²")


class ContourSliceOut(BaseModel):
    """GET /api/v1/surface/contours/{plane}/{mm} — контуры одного среза."""

    version: str = Field(description="Версия ассета — для ETag и `?v=` в UI")
    plane: str = Field(description="Плоскость: axial/sagittal/coronal")
    axis: str = Field(description="Ось MNI, по которой наведён срез (x/y/z)")
    mm: float = Field(description="Фактическое значение среза после квантования сеткой")
    spacing_mm: float = Field(description="Шаг сетки контуров, мм")
    method: str = Field(
        description=(
            "Метод разметки полей Бродмана: `nearest_cortex_vertex` — производная "
            "разметка объёма коры (метки PALS живут на поверхности, а не в объёме)"
        )
    )
    structures: list[ContourShapeOut] = Field(default_factory=list)
    areas: list[ContourShapeOut] = Field(default_factory=list)


class ContoursRef(BaseModel):
    """Ссылка на контуры для ``/meta``: считается без сборки объёмов, O(1)."""

    version: str = Field(description="Версия ассета атласа")
    url: str = Field(description="Базовый URL контуров: ``{url}/{plane}/{mm}``")
    spacing_mm: float = Field(description="Шаг сетки контуров, мм")
    method: str = Field(description="Метод разметки полей Бродмана (производная разметка)")


class ContoursOut(BaseModel):
    """GET /api/v1/surface/contours — метаданные контуров атласа."""

    version: str
    encoding: str = Field(description="Формат контуров (json-paths)")
    spacing_mm: float
    simplify_mm: float = Field(description="Допуск упрощения контуров, мм")
    min_area_mm2: float = Field(description="Минимальная площадь метки на срезе, мм²")
    method: str
    bounds: dict[str, list[float]] = Field(description="Границы сетки по осям MNI, мм")
    planes: dict[str, MriPlaneOut] = Field(description="Плоскости: axial/sagittal/coronal")
    n_structures: int = Field(description="Меток анатомических структур в атласе")
    n_areas: int = Field(description="Полей Бродмана в атласе")
    url: str


# --- Спектр по диапазонам (срез 3.4) ---

class SpectrumBandOut(BaseModel):
    """Мощность одного ритма (δ…high-γ, μ…ψ) со ссылкой на топокарту.

    Мощность — **интеграл PSD по диапазону, мкВ²** (N15): физически сравнимая
    величина между диапазонами разной ширины (среднее PSD, мкВ²/Гц, таким не
    является). Топокарта диапазона строится тем же интегралом по каналам.
    """

    name: str = Field(
        description="Ключ диапазона из `freq_bands`/`functional_bands` (delta…high_gamma, mu…psi)"
    )
    fmin: float
    fmax: float
    power_uv2: float | None = Field(
        default=None,
        description="Интеграл PSD по диапазону, мкВ²; None — частоты не попали в полосу фильтра",
    )
    relative_power: float | None = Field(
        default=None,
        description="Доля диапазона в интеграле всего спектра, 0..1 (N16); None — не измерено",
    )
    median_power_uv2: float | None = Field(
        default=None, description="Медиана мощности диапазона по эпохам, мкВ² (N16)"
    )
    q25_power_uv2: float | None = Field(
        default=None, description="25-й перцентиль мощности по эпохам, мкВ²"
    )
    q75_power_uv2: float | None = Field(
        default=None, description="75-й перцентиль мощности по эпохам, мкВ²"
    )
    band_power_max_uv2: float | None = Field(
        default=None,
        description=(
            "«Полка» (B4, С3): максимум мощности полосы по эпохам сессии, мкВ²; "
            "нормировочная база X % КД и долей разведочного прохода; None — не измерена"
        ),
    )
    psd_peak_uv2_hz: float | None = Field(
        default=None,
        description="Максимум PSD внутри полосы, мкВ²/Гц (B4); None — не измерен",
    )
    psd_peak_hz: float | None = Field(
        default=None,
        description=(
            "Частота максимума PSD внутри полосы, Гц (B4) — вход для выбора "
            "узких поддиапазонов (С3); None — не измерена"
        ),
    )
    topomap_url: str | None = Field(
        default=None, description="URL топокарты диапазона (PNG, ETag); None — не построена"
    )


class SpectrumPeakOut(BaseModel):
    """Гауссов пик над апериодическим фоном (specparam/FOOOF, шаг 2.4).

    ``amplitude_db`` — высота пика над фоном в дБ (10·log10 мощности),
    ``bandwidth_hz`` — ширина пика (FWHM гауссиана в log-пространстве).
    """

    center_hz: float = Field(description="Центровая частота пика, Гц")
    amplitude_db: float = Field(description="Высота над фоном, дБ")
    bandwidth_hz: float = Field(description="Ширина пика, Гц")


# --- Разведочный спектральный проход (С3, B4) ---


class SpectrumExploreLineOut(BaseModel):
    """Строка разведочного списка частот: мощность и плотность одной частоты (С3).

    Одна строка — один бин частотной сетки PSD. Амплитудный диапазон частоты —
    разброс её мощности **по эпохам сессии** (min / квартили / макс), в долях от
    «полки» своей полосы (`SpectrumBandOut.band_power_max_uv2`, базис С0) — так
    δ и γ впервые становятся сравнимыми. Мощность отдельной частоты — PSD × df
    (прямоугольник бина), а не интеграл: у одного бина нет площади под кривой.
    """

    freq_hz: float = Field(description="Частота бина, Гц")
    band_key: str = Field(
        description="Ключ ритма `freq_bands`, которому принадлежит частота (полуинтервал [lo, hi))",
    )
    psd_uv2_hz: float = Field(
        description="Плотность частоты (среднее по каналам и эпохам), мкВ²/Гц",
    )
    power_uv2: float | None = Field(
        default=None, description="Мощность бина (PSD × df), мкВ²; None — df не измерен",
    )
    psd_share: float | None = Field(
        default=None,
        description="Доля от пика PSD своей полосы (`psd_peak_uv2_hz`), 0…1; None — не измерена",
    )
    power_share: float | None = Field(
        default=None,
        description=(
            "Доля мощности бина от «полки» своей полосы "
            "(`band_power_max_uv2`); None — не измерена"
        ),
    )
    amp_min_share: float | None = Field(
        default=None,
        description="Минимум мощности частоты по эпохам, доля от «полки» своей полосы",
    )
    amp_q25_share: float | None = Field(
        default=None,
        description="25-й перцентиль мощности частоты по эпохам, доля от «полки» своей полосы",
    )
    amp_median_share: float | None = Field(
        default=None,
        description="Медиана мощности частоты по эпохам, доля от «полки» своей полосы",
    )
    amp_q75_share: float | None = Field(
        default=None,
        description="75-й перцентиль мощности частоты по эпохам, доля от «полки» своей полосы",
    )
    amp_max_share: float | None = Field(
        default=None,
        description="Максимум мощности частоты по эпохам, доля от «полки» своей полосы",
    )


class SpectrumExploreOut(BaseModel):
    """Разведочный спектральный проход (С3) — вход для выбора полос С1.

    Список частот с мощностью, плотностью и амплитудными диапазонами по эпохам
    **в нормированных единицах** (концепция §6): по нему исследователь выбирает
    узкие поддиапазоны пакета. Выбор полос за числами не стоит — проход только
    показывает измерения (`docs/rules/dipoles.md`).
    """

    df_hz: float = Field(description="Ширина бина частотной сетки, Гц (мощность = PSD × df)")
    power_basis: str = Field(
        description="Базис нормировки мощности и амплитуд (С0): доля от «полки» своей полосы",
    )
    psd_basis: str = Field(
        description="Базис нормировки плотности (С0): доля от пика PSD своей полосы",
    )
    lines: list[SpectrumExploreLineOut] = Field(
        default_factory=list, description="Строки — по возрастанию частоты (сетка PSD)",
    )


class SpectrumResult(BaseModel):
    """Результат задачи спектра записи (``kind=spectrum``).

    PSD считается по эпохам записи (Welch или multitaper) и отдаётся **числами** —
    UI сам рисует гистограмму по диапазонам. Топокарты — только картинки (PNG),
    пиксели UI не считает: то же правило, что для срезов МРТ (срез 3.2).
    """

    recording_id: str
    channels: list[str] = Field(description="Каналы, попавшие в расчёт (порядок монтажа)")
    missed_channels: list[str] = Field(
        default_factory=list, description="Каналы без позиции в монтаже — в топокарту не входят"
    )
    sfreq: float
    epoch_length_ms: float
    n_epochs: int = Field(description="Сколько эпох попало в PSD")
    n_fft: int = Field(
        description="Длина окна Welch, отсчётов; для multitaper — длина окна анализа (эпоха)"
    )
    psd_method: str = Field(
        default="welch",
        description="Метод PSD (N17): welch | multitaper",
    )
    filter_band_hz: list[float] | None = Field(
        default=None, description="Полоса фильтра, на которой считался спектр; None — без фильтра"
    )
    notch_hz: float | None = None
    freqs: list[float] = Field(description="Частоты PSD, Гц")
    psd_mean_uv2: list[float] = Field(description="PSD, усреднённый по каналам, мкВ²/Гц")
    bands: list[SpectrumBandOut] = Field(default_factory=list)
    explore: SpectrumExploreOut | None = Field(
        default=None,
        description=(
            "Разведочный спектральный проход (С3): список частот с нормированными "
            "величинами и амплитудными диапазонами по эпохам; None — результат "
            "вычислен прошлой версией кода без прохода"
        ),
    )
    iaf_hz: float | None = Field(
        default=None,
        description="Индивидуальная пиковая α-частота (IAF), Гц (N16); None — мало бинов в полосе α",
    )
    theta_beta_ratio: float | None = Field(
        default=None,
        description="Индекс θ/β по интегральным мощностям (N16); None — θ или β не измерены",
    )
    theta_alpha_beta_ratio: float | None = Field(
        default=None,
        description="Индекс (θ+α)/β по интегральным мощностям (N16); None — диапазоны не измерены",
    )
    aperiodic_exponent: float | None = Field(
        default=None,
        description="Наклон апериодической 1/f-компоненты (specparam); None — фит не сошёлся",
    )
    aperiodic_offset: float | None = Field(
        default=None,
        description="Смещение апериодической 1/f-компоненты в log10(мкВ²/Гц); None — фит не сошёлся",
    )
    aperiodic_fit_uv2: list[float] = Field(
        default_factory=list,
        description="Кривая фона на сетке `freqs`, мкВ²/Гц (рисуется поверх PSD)",
    )
    peaks: list[SpectrumPeakOut] = Field(
        default_factory=list,
        description="Гауссовые пики над фоном, по убыванию высоты (specparam)",
    )
    fit_r_squared: float | None = Field(
        default=None,
        description="Качество 1/f-фита, R² в log-пространстве; None — фит не сошёлся",
    )
    topomap_version: str = Field(description="Версия топокарт (в URL — против «залипания» кэша)")
    warnings: list[str] = Field(default_factory=list)
    duration_sec_calc: float = 0.0


# --- Быстрый расчёт диполей (срез 3.4) ---

class DipoleScanPointOut(BaseModel):
    """Один диполь быстрого расчёта (одна эпоха → одна точка в импульсе GFP).

    Быстрый режим жертвует точностью ради времени: для эпохи берётся **один**
    отсчёт (пик GFP) и положение диполя ищется перебором узлов объёмной сетки
    на сферической модели головы — без BEM и без `mne.fit_dipole`.
    """

    epoch_index: int = Field(
        description=(
            "Номер эпохи нарезки (0-based) **включая отброшенные BAD_** — позиция "
            "в drop_log; он же ключ связи с таблицей эпох БД"
        ),
    )
    time_ms: float = Field(description="Время пика GFP внутри эпохи, мс")
    head_coords: list[float] = Field(description="Позиция в системе координат головы, мм")
    mni_coords: list[float] | None = Field(
        default=None, description="MNI (мм); None — fsaverage недоступен, точка не наводится"
    )
    moment: list[float] = Field(
        description=(
            "Единичный вектор момента диполя (направление); знак стабилизирован вдоль "
            "траектории — dot с моментом предыдущей эпохи ≥ 0 (срез 3.11)"
        ),
    )
    amplitude_nam: float = Field(description="Амплитуда момента, нА·м")
    gof: float = Field(description="Goodness of fit, 0..1")
    riv: float | None = Field(
        default=None,
        description=(
            "Доля отбелённой невязки (in-band ковариация шума), 2.6/N23: "
            "кросс-полосной фильтр доверия. GOF между полосами не сравним "
            "(узкая полоса завышает R²), RIV — сравним. `null` — не посчитан"
        ),
    )
    ci_mm: float | None = Field(
        default=None,
        description=(
            "Радиус доверительной области позиции, мм (2.6/N23): «плато» сетки "
            "(узлы в пределах ΔGOF от лучшего); `null` — не оценён"
        ),
    )
    anatomical_structure: str | None = Field(
        default=None,
        description=(
            "Ближайшая анатомическая структура по MNI-координате (aparc+aseg — тот "
            "же атлас, что и контуры срезов); None — координат/метки нет"
        ),
    )
    brodmann_area: str | None = Field(
        default=None,
        description="Ближайшее поле Бродмана объёмного атласа, например BA17-lh",
    )
    structure_distance_mm: float | None = Field(
        default=None,
        description=(
            "Расстояние от точки до ближайшей структуры, мм (шаг 1.4); "
            "None — координат/атласа нет"
        ),
    )
    brodmann_distance_mm: float | None = Field(
        default=None,
        description=(
            "Расстояние от точки до ближайшего узла поля Бродмана, мм (шаг 1.4); "
            "None — координат/атласа нет"
        ),
    )
    outside_brain: bool | None = Field(
        default=None,
        description=(
            "Точка вне маски мозга brainmask (шаг 1.4): у такой строки подпись "
            "«вне мозга (~N мм до X)» вместо выдуманной атрибуции; "
            "None — маска недоступна"
        ),
    )


class DipoleScanResult(BaseModel):
    """Результат задачи быстрого расчёта диполей (``kind=dipoles``)."""

    recording_id: str
    method: str = Field(description="Метод расчёта: `fast_grid` — перебор сетки, сферическая модель")
    reference: str = Field(
        default="average",
        description="Референс расчёта: уточнение эпохи (dipole_refine) обязано повторить нарезку",
    )
    reference_channels: list[str] | None = Field(
        default=None, description="Каналы custom-референса; None — average"
    )
    brodmann_method: str | None = Field(
        default=None,
        description=(
            "Метод BA-атрибуции (шаг 1.4): `nearest_cortex_vertex` — производная "
            "разметка объёмного атласа (тот же источник, что у контуров среза); "
            "None — результат записан до появления признака"
        ),
    )
    channels: list[str]
    sfreq: float
    epoch_length_ms: float
    filter_band_hz: list[float] | None = None
    notch_hz: float | None = None
    n_epochs_total: int = Field(description="Сколько эпох нарезано (включая отброшенные)")
    n_epochs_used: int = Field(description="Сколько эпох прошло reject-фильтр")
    bad_epoch_indexes: list[int] = Field(
        default_factory=list,
        description=(
            "Номера отброшенных эпох (сетка drop_log с непустой причиной: BAD_ "
            "или TOO_SHORT); индикатор эпох UI и таймлайн нумеруют эпохи так же"
        ),
    )
    grid_mm: float = Field(description="Шаг объёмной сетки поиска, мм")
    points: list[DipoleScanPointOut] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)
    duration_sec_calc: float = 0.0


class DipoleRefineResult(BaseModel):
    """Результат точного уточнения одной эпохи (``kind=dipole_refine``, F19).

    «Было/стало» в одном контракте: узел сетки (быстрый режим) и точка
    `mne.fit_dipole` на BEM в окне вокруг того же пика GFP. `grid_gof_bem` — GOF
    узла сетки, посчитанный на BEM-модели (позиция фиксирована): честная оценка
    ошибки сетки без подмены метода. Этот дешёвый шаг считается **первым**, и
    если свободный фит не удался (`free_fit=false`), в `point` остаётся именно
    оценка узла на BEM, а причина — в `warnings`.
    """

    recording_id: str
    method: str = Field(description="Метод уточнения: `bem_fit`")
    epoch_index: int = Field(description="Номер эпохи нарезки быстрого расчёта (с 0)")
    time_ms: float = Field(description="Время пика GFP эпохи, мс")
    window_ms: list[float] = Field(description="Окно фитинга вокруг пика [от, до], мс")
    halfwin_ms: float = Field(
        default=0.0,
        description="Половина окна свободного фитинга, мс (0 — фитился только пик GFP)",
    )
    fast_head_coords: list[float] = Field(description="Узел сетки (быстрый режим), head, мм")
    fast_gof: float = Field(description="GOF узла сетки на сферической модели, 0..1")
    grid_gof_bem: float | None = Field(
        default=None,
        description="GOF того же узла на BEM (позиция фиксирована); None — не посчитан",
    )
    shift_mm: float = Field(description="Сдвиг позиции после уточнения относительно узла сетки, мм")
    free_fit: bool = Field(
        default=True,
        description="Свободный фит окна выполнен; False — показана оценка узла сетки на BEM",
    )
    point: DipoleScanPointOut = Field(description="Уточнённая точка (BEM, max GOF в окне)")
    warnings: list[str] = Field(default_factory=list)
    duration_sec_calc: float = 0.0


class EloretaPeakOut(BaseModel):
    """Пик eLORETA-распределения на одной эпохе (остаток B9, dipoles.md п.5)."""

    mni_mm: list[float] = Field(
        description="Координата пика, мм (кадр fsaverage-MNI — тот же, что у диполей)",
    )
    value: float = Field(
        description="|амплитуда| пика, условные единицы eLORETA (не калиброваны в нАм)",
    )
    time_ms: float = Field(description="Время пика внутри окна эпохи, мс (отсчёт эпохи)")
    structure_name: str | None = Field(
        default=None, description="Ближайшая структура aparc+aseg; None — атлас недоступен",
    )
    structure_distance_mm: float | None = None
    area_name: str | None = Field(default=None, description="Ближайшее поле Бродмана")
    area_distance_mm: float | None = None
    outside_brain: bool | None = None


class EloretaRoiOut(BaseModel):
    """Доля энергии eLORETA на структуре (от суммарной по эпохе)."""

    structure: str
    share: float = Field(description="Доля суммарной энергии, 0..1")


class EloretaResult(BaseModel):
    """Результат eLORETA одной эпохи (``kind=eloreta``, остаток B9).

    **Не полные карты** (п.5 `docs/rules/dipoles.md`): объём stc × N полос
    упирается в ``JOB_RESULT_MAX_BYTES`` и в отсутствующую концепцию
    визуализации — на выходе пик распределения (координата + анатомия из
    общего источника ``atlas_contours``) и доли энергии по структурам
    (топ-8 + «прочие»). eLORETA-значения условные (не откалиброваны в нАм);
    пик — ориентир для перекрёстной проверки с быстрым расчётом и refine,
    а не замена точечного фита.
    """

    recording_id: str
    method: str = Field(description="Метод: `eloreta`")
    epoch_index: int = Field(description="Номер эпохи нарезки быстрого расчёта (с 0)")
    time_ms: float = Field(description="Время пика GFP эпохи, мс")
    window_ms: list[float] = Field(description="Окно усреднения вокруг пика GFP [от, до], мс")
    halfwin_ms: float = Field(
        default=0.0,
        description="Половина окна, мс (0 — один отсчёт пика GFP)",
    )
    peak: EloretaPeakOut = Field(description="Пик распределения |amplitude|")
    roi: list[EloretaRoiOut] = Field(
        default_factory=list,
        description="Топ структур по доле энергии; пусто — атлас недоступен",
    )
    other_share: float = Field(
        description="Доля энергии вне топ-структур (включая вершины вне атласа), 0..1",
    )
    n_sources: int = Field(description="Вершин в source space fsaverage")
    n_channels: int = Field(description="Каналов в расчёте")
    lambda2: float = Field(description="Регуляризация inverse-оператора (из конфига)")
    warnings: list[str] = Field(default_factory=list)
    duration_sec_calc: float = 0.0


class SpectrogramResult(BaseModel):
    """Результат задачи спектрограммы канала (``kind=spectrogram``).

    Считается STFT (короткое окно + перекрытие) по **одному** каналу записи —
    это то, что рисует раздел «ЭЭГ» под треком. Сетка значений приходит не в
    JSON, а бинарным контейнером (``SpectrogramGridHeader``, ``grid_url``):
    строк на частоты × столбцов на времена слишком много для JSON-ответа.
    """

    recording_id: str
    channel: str = Field(description="Канал, по которому посчитана спектрограмма")
    channels: list[str] = Field(default_factory=list, description="Каналы записи, попавшие в расчёт")
    mix_channels: list[str] = Field(
        default_factory=list,
        description=(
            "Электроды, усреднённые в виртуальном канале (mix:*); пусто — "
            "спектрограмма обычного канала"
        ),
    )
    sfreq: float
    duration_sec: float = Field(description="Длительность записи, с")
    window_ms: float = Field(description="Длина окна STFT, мс")
    overlap_pct: float = Field(description="Перекрытие окон, %")
    fmax_hz: float = Field(description="Верхняя частота сетки, Гц")
    n_fft: int = Field(description="Длина окна FFT, отсчётов")
    filter_band_hz: list[float] | None = Field(
        default=None, description="Полоса фильтра, на которой считалась спектрограмма; None — без фильтра"
    )
    notch_hz: float | None = None
    freqs: list[float] = Field(description="Частоты сетки (строки), Гц")
    times: list[float] = Field(description="Времена центров окон (столбцы), с")
    reference: str = Field(
        default="average",
        description="Ссылка, на которой считалась спектрограмма (нужна ленивому пересчёту сетки, A11)",
    )
    reference_channels: list[str] = Field(
        default_factory=list,
        description="Каналы своей ссылки; пусто — средняя по каналам",
    )
    db_min: float = Field(description="Пол шкалы, дБ")
    db_max: float = Field(description="Потолок шкалы, дБ")
    grid_url: str = Field(description="URL бинарной сетки (float32, frequency-major)")
    grid_version: str = Field(description="Отпечаток расчёта: входит в URL/ETag сетки")
    warnings: list[str] = Field(default_factory=list)
    duration_sec_calc: float = 0.0


class AnalyzeResponse(BaseModel):
    """POST /api/v1/analyze (и результат job) — итог полного пайплайна."""

    session_id: str
    filename: str
    n_channels: int
    sfreq: float
    duration_sec: float
    epoch_length_ms: float
    freq_band: str
    n_epochs_total: int = Field(description="Сколько эпох нарезано (включая отброшенные)")
    n_epochs_used: int = Field(description="Сколько эпох прошло reject-фильтр")
    n_epochs_dropped: int = Field(default=0, description="Отброшено reject-фильтром")
    n_artifacts: int
    artifact_types: dict[str, int] = Field(
        default_factory=dict,
        description="Счётчики артефактов по видам детекции (ключи — `ArtifactKind`)",
    )
    frequency_powers: dict[str, float]
    surface: SurfaceRef
    dipoles: list[DipoleFit]
    best_fit_dipoles: list[BestFitDipole]
    epochs: list[EpochSummary] = Field(
        default_factory=list,
        description=(
            "Все нарезанные эпохи (включая отброшенные) — источник строк таблицы `epochs` "
            "и связи `dipoles.epoch_id` в БД (F21)"
        ),
    )
    n_dipole_fit: int = Field(default=0, description="Сколько эпох дало хотя бы один диполь (F18)")
    n_dipole_errors: int = Field(default=0, description="Сколько эпох точного фитинга упало (F18)")
    dipole_error_samples: list[str] = Field(
        default_factory=list, description="Первые тексты ошибок фитинга (до 5): счётчик без текста не помогает"
    )
    warnings: list[str] = Field(
        default_factory=list, description="Предупреждения пайплайна: клиент обязан показать их пользователю"
    )
    results_file: str
    pipeline: PipelineInfo


class JobCreated(BaseModel):
    """202-ответ POST /api/v1/jobs."""

    job_id: str
    status: JobState
    poll_url: str
    result_url: str | None = None


class JobStatus(BaseModel):
    """GET /api/v1/jobs/{job_id} — состояние задачи (этап + прогресс 0..1)."""

    job_id: str
    kind: str = Field(description="Тип задачи: analyze | preprocess | spectrum | dipoles")
    status: JobState
    stage: str = Field(description="Текущий этап пайплайна")
    progress: float = Field(default=0.0, ge=0.0, le=1.0)
    message: str = ""
    epochs_done: int = Field(default=0, description="Сколько эпох уже обработано (детальный прогресс)")
    epochs_total: int = Field(default=0, description="Сколько эпох в текущем этапе (0 — этап без эпох)")
    filename: str | None = None
    session_id: str | None = None
    created_at: datetime
    started_at: datetime | None = None
    finished_at: datetime | None = None
    elapsed_sec: float | None = None
    error: str | None = None
    error_traceback: str | None = Field(
        default=None, description="Хвост traceback при провале задачи (для разворота в UI, N31)"
    )
    result_url: str | None = None


class KdCriteriaOut(BaseModel):
    """Паспорт критерия КД (С0) в манифесте прогона: пороги и базисы нормировки."""

    kd_moment_share: float | None = Field(
        default=None,
        description="Порог «доля от максимума поддиапазона»; None — методика не задала",
    )
    kd_gof_min: float | None = Field(
        default=None, description="Порог GOF (скалярный fallback методики); None — не задан",
    )
    kd_gof_min_by_band: dict[str, float] = Field(
        default_factory=dict,
        description=(
            "Фактический по-полосный порог GOF прогона (manifest v3): форма "
            "перекрывает методику, полоса без записи — экспертная интерполяция"
        ),
    )
    kd_moment_basis: str | None = Field(
        default=None, description="Базис порога момента: «доля от максимума поддиапазона»",
    )
    kd_gof_basis: str | None = Field(
        default=None, description="Базис порога GOF: «абсолютный» (доля дисперсии)",
    )


class RunManifestOut(BaseModel):
    """Run manifest задачи: на чём, чем и на каких данных посчитано (N40/4.6).

    Версии/отпечатки — те же источники, что `/meta` и manifest внутри
    session-пакета: задача обязана честно сказать про своё окружение рядом
    со своим результатом, а не заставлять сверять сборки вручную.
    """

    manifest_version: int = Field(description="Версия формата манифеста")
    kind: str | None = Field(description="Вид задачи (analyze/preprocess/…)")
    recording_id: str | None = Field(description="Запись задачи; None — файловый анализ")
    params_sig: str | None = Field(description="Отпечаток параметров прогона (repr формы)")
    finished_at: str | None = Field(description="Завершение задачы (ISO); None — ещё идёт")
    versions: dict[str, str | None] = Field(
        description="Python/MNE/NumPy/SciPy/SQLAlchemy и др. — как в /meta",
    )
    assets: dict[str, str] = Field(
        description="Отпечатки ассетов FSAverage (меш, МРТ, атлас) — как в /meta",
    )
    criteria: KdCriteriaOut = Field(
        description="Паспорт критерия КД (С0): пороги и базисы нормировки",
    )


class BundleResult(BaseModel):
    """Результат задачи пакета сессии (kind=bundle): zip в дисковом кэше."""

    format: str = Field(description="Формат пакета: session (EDF+параметры+результаты) | bids")
    sig: str = Field(description="Входной отпечаток сборки — ключ zip в дисковом кэше и ETag")
    files: list[str] = Field(description="Внутренние пути файлов архива")
    size_bytes: int = Field(description="Размер zip на диске")
    warnings: list[str] = Field(
        default_factory=list, description="Честные предупреждения (EDF не найден и т.п.)",
    )
    zip_url: str | None = Field(
        default=None,
        description="Ссылка на скачивание (собирается роутом, как html_url отчёта)",
    )


class ArtifactThresholds(BaseModel):
    """Активные пороги детекции артефактов и reject-фильтра."""

    z_score_threshold: float
    zscore_window_sec: float = Field(
        description="Окно скользящих медианы/MAD для z-score, с (устойчивость к нестационарности)",
    )
    peak_to_peak_threshold_uv: float
    flat_line_threshold_uv: float
    flat_line_min_duration_ms: float
    muscle_min_duration_ms: float = Field(
        description="Минимальная длительность мышечного (ЭМГ) эпизода, мс",
    )
    break_min_duration_ms: float = Field(
        description="Минимальная длительность разрыва записи, мс",
    )
    line_noise_ratio: float = Field(
        description="Во сколько раз пик 50/60 Гц должен превышать соседние частоты",
    )
    clipping_share: float = Field(
        description="Доля отсчётов у предела АЦП в окне, с которой объявляется клиппинг",
    )
    pop_step_uv: float = Field(description="Шаг ступеньки всплеска электрода (pop), мкВ")
    bad_channel_z: float = Field(
        description="Порог z-score дисперсии канала для списка bad (плохие каналы)",
    )


# --- Сквозной автоотчёт (раздел «Итоги», задача ``kind=report``) ---------------


class ReportQcSummaryOut(BaseModel):
    """Числа QC части 1 отчёта — те же, что стадия ``artifacts`` раздела EDF."""

    status: RecordStatus = Field(description="Светофор записи: ok | warn | bad")
    reasons: list[str] = Field(default_factory=list, description="Причины вердикта")
    good_data_percent: float = Field(description="Доля чистых данных, %")
    line_noise_level: float | None = Field(
        default=None, description="Сетевой шум: пик 50/60 Гц к фону (≥1); None — не измерен",
    )
    snr_db_median: float | None = Field(default=None, description="Медиана SNR по каналам, дБ")
    bad_channels: list[str] = Field(default_factory=list, description="Плохие каналы (авто)")
    dead_channels: list[str] = Field(default_factory=list, description="Мёртвые каналы")
    artifact_types: dict[str, int] = Field(
        default_factory=dict, description="Счётчики зон по видам (ключи — ArtifactKind)",
    )
    artifact_share_by_kind: dict[str, float] = Field(
        default_factory=dict, description="Средняя по каналам доля времени по видам, 0..1",
    )
    n_channels: int = Field(description="Каналов после монтажа 10-20")


class ReportNameCountOut(BaseModel):
    """Строка «название | эпох активно | доля | медианный GOF» одной полосы."""

    name: str = Field(description="Анатомическая структура или поле Бродмана")
    count: int = Field(description="Эпох, чья лучшая точка локализована сюда")
    share: float = Field(description="Доля от числа точек полосы, 0..1")
    median_gof: float | None = Field(
        default=None,
        description=(
            "Медиана GOF по точкам названия **внутри своей полосы**: между полосами "
            "GOF не сравним (docs/rules/dipoles.md, принцип 3), RIV — сравним"
        ),
    )


class ReportDynamicsOut(BaseModel):
    """Динамика активности структуры: доля эпох по 5 равным бинам времени."""

    name: str
    shares: list[float] = Field(
        description="Доля эпох бина, где структура была лучшей локацией, 0..1 (5 бинов)",
    )


class FlowTransitionOut(BaseModel):
    """Переход «структура → структура» магистрали потока (срез 3).

    Только **смены** структуры на траектории позиций своей полосы; ``share`` —
    доля от всех переходов полосы (``services/flow_metrics.py``).
    """

    from_structure: str = Field(description="Структура-источник перехода")
    to_structure: str = Field(description="Структура-приёмник перехода")
    count: int = Field(description="Число переходов этой пары")
    share: float = Field(description="Доля от всех переходов полосы, 0..1")


class ReportBandSummaryOut(BaseModel):
    """Агрегаты одной полосы пакета в части 2 отчёта."""

    band_key: str = Field(description="Ключ полосы: freq_bands / functional_bands")
    band_hz: list[float] = Field(description="Границы полосы, Гц")
    n_epochs_used: int = Field(description="Эпох прошло отбраковку")
    n_points: int = Field(description="Точек расчёта (одна на эпоху)")
    n_no_attribution: int = Field(description="Точек без названной структуры")
    median_gof: float | None = None
    median_riv: float | None = Field(
        default=None, description="Медиана RIV — единственный кросс-полосной фильтр (2.6/N23)",
    )
    rotation_ccw_share: float | None = Field(
        default=None,
        description=(
            "Доля тройек траектории с поворотом против часовой (взгляд снаружи "
            "сферы, срез 2); среди троек с определённым знаком; None — троек нет"
        ),
    )
    rotation_cw_share: float | None = Field(
        default=None,
        description="Доля тройек с поворотом по часовой; rotation_ccw_share + rotation_cw_share = 1",
    )
    rotation_triples: int | None = Field(
        default=None,
        description="Плоских тройек с определённым знаком (знаменатель долей вращения)",
    )
    flow_orderliness: float | None = Field(
        default=None,
        description=(
            "Упорядоченность потока (срез 3): R = |Σ dᵢ| / Σ|dᵢ| по векторам "
            "смещения траектории позиций, 0…1; None — не измерено"
        ),
    )
    flow_steps: int | None = Field(
        default=None, description="Число векторов смещения (шагов траектории позиций)",
    )
    flow_basis: str | None = Field(
        default=None,
        description="Базис координат потока: mni | head (смешивать системы нельзя)",
    )
    flow_top_transitions: list[FlowTransitionOut] = Field(
        default_factory=list,
        description=(
            "Магистраль потока (срез 3): топ переходов «структура → структура» "
            "по траектории позиций своей полосы (только смены структуры)"
        ),
    )
    top_structures: list[ReportNameCountOut] = Field(default_factory=list)
    top_brodmann: list[ReportNameCountOut] = Field(default_factory=list)
    dynamics: list[ReportDynamicsOut] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)


class RoiBandCellOut(BaseModel):
    """Ячейка ROI × полоса (4.5): числа своей полосы, без межполосных сумм.

    ``median_gof``/``gof_pass`` — только **внутри** полосы (принцип 3
    ``docs/rules/dipoles.md``: между полосами GOF не сравним).
    """

    count: int = Field(description="Точек ROI в этой полосе")
    share: float = Field(description="Доля от числа точек полосы, 0..1")
    median_gof: float | None = None
    median_amplitude_nam: float | None = Field(
        default=None, description="Медиана амплитуды момента (нАм) внутри полосы",
    )
    gof_pass: int = Field(
        description="Точек с GOF ≥ roi_gof_threshold внутри своей полосы",
    )


class RoiRowOut(BaseModel):
    """Строка ROI (структура или поле Бродмана): итог по полосам + ячейки."""

    name: str
    hemisphere: str = Field(description="Производная от имени: lh | rh | mid")
    count: int = Field(description="Всего точек по всем полосам")
    bands: dict[str, RoiBandCellOut] = Field(
        default_factory=dict, description="Ячейки по ключам полос (порядок — RoiAggregateOut.bands)",
    )


class RoiAggregateOut(BaseModel):
    """ROI-агрегат пакета автоотчёта (4.5): строки ROI × полосы + полушария.

    Источник — точки того же прогона, что и HTML отчёта: UI-вкладка «ROI» и
    секция отчёта показывают одни числа (один вызов ``roi.aggregate_roi``).
    """

    gof_threshold: float = Field(description="Порог «надёжной» точки, внутреполосный")
    bands: list[str] = Field(description="Порядок колонок — ключи полос пакета")
    n_points_total: int = Field(description="Точек во всех полосах")
    structures: list[RoiRowOut] = Field(default_factory=list)
    brodmann: list[RoiRowOut] = Field(default_factory=list)
    n_structure_names: int = Field(
        description="Всего названий структур (показан топ — сколько скрыто, видно из разницы)",
    )
    n_brodmann_names: int = Field(description="Всего названий полей Бродмана")
    hemisphere_counts: dict[str, int] = Field(
        default_factory=dict, description="Точек по полушариям по структурам: lh/rh/mid",
    )
    n_without_structure: int = Field(description="Точек без названной структуры")


class ReportResult(BaseModel):
    """Результат задачи автоотчёта (``kind=report``).

    HTML отчёта — отдельный ассет по ``html_url`` (ETag из ``report_version``):
    документ самодостаточный и тяжёлый, поэтому в JSON идут только агрегаты
    для шапки раздела и ссылка.
    """

    recording_id: str
    filename: str = Field(description="Имя файла записи (в заголовке отчёта)")
    html_sig: str = Field(description="Отпечаток параметров — имя HTML в дисковом кэше")
    report_version: str = Field(description="ETag HTML (хеш содержимого)")
    html_url: str = Field(
        default="", description="GET HTML отчёта (заполняется роутом по job_id)",
    )
    qc: ReportQcSummaryOut = Field(description="Числа QC части 1 (светофор, каналы, виды)")
    filter_band_hz: list[float] | None = Field(
        default=None, description="Полоса пропускания части 1; None — без band-pass",
    )
    notch_hz: float | None = None
    reference: str = "average"
    filter_method: str = Field(default="none", description="Метод полосового фильтра")
    n_epochs_total: int = Field(description="Эпох нарезано")
    n_epochs_used: int = Field(description="Эпох прошло отбраковку")
    rejected_epochs: int = Field(description="Эпох отброшено (BAD_)")
    bands: list[ReportBandSummaryOut] = Field(
        default_factory=list, description="Агрегаты пакета по полосам (часть 2)",
    )
    roi: RoiAggregateOut | None = Field(
        default=None,
        description=(
            "ROI-агрегат пакета (4.5, вкладка «ROI»); None — отчёт собран "
            "до появления поля (старый результат задачи)"
        ),
    )
    warnings: list[str] = Field(default_factory=list)
    duration_sec_calc: float = 0.0


class ReportHtmlOut(BaseModel):
    """Метаданные HTML-отчёта раздела «Итоги», собранного по готовому результату.

    Оба отчёта группового анализа (Тип 1 «Сравнение», Тип 2 «Группа») — не
    задача, а ленивая сборка документа из уже посчитанных чисел
    (``services/group_reports.py``): здесь только подпись, версия ассета и
    ссылка; сам HTML — отдельный ассет с ETag/304 ниже.
    """

    title: str = Field(description="Заголовок документа — подпись в шапке раздела")
    html_sig: str = Field(description="Отпечаток источника — имя HTML в дисковом кэше")
    report_version: str = Field(description="ETag HTML (хеш содержимого)")
    html_url: str = Field(description="GET HTML отчёта (заполняется роутом)")
    warnings: list[str] = Field(
        default_factory=list,
        description="Предупреждения источника — пилюля UI без чтения документа",
    )


class MetaResponse(BaseModel):
    """GET /api/v1/meta — версия схемы, окружение и параметры (для UI и provenance)."""

    app: str
    app_version: str
    api_prefix: str
    schema_version: str = "1"
    python_version: str
    platform: str
    mne_version: str
    numpy_version: str
    scipy_version: str
    sqlalchemy_version: str
    trimesh_version: str | None = None
    subjects_dir: str
    fsaverage_trans: str
    bem_source: str | None = Field(
        default=None,
        description=(
            "Откуда BEM при первом обращении: precomputed (файл установки) | "
            "cached (кэш расчёта) | computable (считается из .surf) | missing; "
            "без расчёта — services/fsaverage_assets.py"
        ),
    )
    trans_source: str | None = Field(
        default=None,
        description=(
            "Откуда transform при первом обращении: precomputed | cached | "
            "computable (расчёт из fsaverage-fiducials.fif) | missing"
        ),
    )
    upload_dir: str
    results_dir: str
    cache_dir: str
    database_backend: str
    surface_version: str
    surface_url: str
    standard_channels: list[str]
    channel_positions: dict[str, list[float]] = Field(
        default_factory=dict,
        description=(
            "Позиции датчиков монтажа для карты-силуэта головы в UI: [x, y] в [-1, 1], "
            "нос — +y; пусто — монтаж недоступен, UI рисует список каналов"
        ),
    )
    epoch_lengths_ms: list[float]
    freq_bands: dict[str, list[float]] = Field(
        description=(
            "Базовые октавные полосы (ключи стабильны — адрес результатов): "
            "δ, δ/θ, θ, α, β, γ, γ-high; источник — core/config.py"
        ),
    )
    kd_gof_min_by_band: dict[str, float] = Field(
        default_factory=dict,
        description=(
            "Дефолт порога GOF полосы для «Опций расчётов диполов» (доля 0…1): "
            "экспертная интерполяция δ 0.90 → γ 0.775 (консультация 29.10.2026), "
            "правится в UI и запоминается"
        ),
    )
    kd_moment_share: float | None = Field(
        default=None,
        description=(
            "Дефолт порога «момент ≥ X % максимума полосы» (доля 0…1); "
            "X = 5 % — эксперт методики (29.10.2026, KD_MOMENT_SHARE)"
        ),
    )
    functional_bands: dict[str, list[float]] = Field(
        default_factory=dict,
        description=(
            "Функциональные ритмы (μ, σ, κ, τ, λ, ψ) — только пресеты фильтра "
            "диполей, в спектр/топокартах не участвуют; источник — core/config.py"
        ),
    )
    signal_levels: list[int] = Field(
        default_factory=list, description="Уровни пирамиды сигналов для вьюера (×1…×16)"
    )
    signal_base_points: int = Field(
        default=4000, description="Точек на канал на уровне ×1 (2 × ширина вьюпорта)"
    )
    artifact_thresholds: ArtifactThresholds
    dipole_fit_decim: int
    dipole_fit_max_epochs: int
    dipole_fit_n_jobs: int = Field(description="Потоков на эпоху в точном фитинге (F19)")
    dipole_fit_sec_per_point: float = Field(
        description="Оценка времени одной точки траектории, с — подсказка «сколько ждать» до запуска",
    )
    dipole_fit_experimental: bool = Field(
        description=(
            "Точный фитинг помечен экспериментальным: дефолты (все эпохи, decim=5) "
            "означают часы счёта, поэтому синхронный /analyze для него не рекомендуется"
        ),
    )
    dipole_refine_halfwin_ms: float = Field(
        description="Дефолтное окно уточнения, мс (0 — свободный фит только по пику GFP)",
    )
    dipole_refine_halfwin_max_ms: float = Field(
        description="Предел окна уточнения из формы, мс — каждый отсчёт стоит ≈7 с",
    )
    dipole_refine_sec_fixed: float = Field(
        description="Постоянная цена уточнения (оценка узла сетки на BEM), с — замер, не параметр",
    )
    dipole_refine_sec_per_sample: float = Field(
        description="Оценка времени одного отсчёта свободного фита в окне, с — подсказка «сколько ждать»",
    )
    dipole_refine_n_jobs: int = Field(
        description=(
            "Потоков fit_dipole в уточнении (-1 — все ядра); параллелизм работает "
            "только при установленном joblib (опциональная зависимость MNE)"
        ),
    )
    max_concurrent_jobs: int
    cors_origins: list[str]
    mri_slices: MriSliceRef = Field(
        description="Срезы МРТ (T1) для проекций: версия, базовый URL, шаг сетки"
    )
    mri_volumes: MriVolumeRef = Field(
        description="Тома fsaverage «как есть»: URL, имена, affine T1 (граница пространств клиента)"
    )
    contours: ContoursRef = Field(
        description="Контуры атласа (структуры + поля Бродмана): версия, URL, метод"
    )


# ---------- read-API сессий (4.7, Фаза 5: вход группового анализа) ----------


class SessionSummaryOut(BaseModel):
    """Строка списка сессий (``GET /sessions``, 4.7).

    Сессия — строка ``sessions``: один успешный прогон (legacy ``/analyze`` или
    задача UI-раздела). Счётчики — агрегаты дочерних строк ``epochs``/``dipoles``
    (источник — тот же, что write-API 4.4).
    """

    id: str
    recording_id: str | None = Field(
        default=None,
        description="Запись-владелец (каскад TTL); None — legacy-строка без файла",
    )
    kind: str = Field(
        description="Источник: legacy | preprocess | dipoles | dipole_refine | spectrogram",
    )
    filename: str | None = None
    n_channels: int | None = None
    sfreq: float | None = None
    duration_sec: float | None = None
    epoch_length_ms: float | None = None
    freq_band: str | None = Field(default=None, description="Полоса прогона, «lo-hi» Гц")
    created_at: datetime | None = None
    n_epochs: int = Field(description="Строк в epochs (включая отброшенные)")
    n_epochs_rejected: int = Field(description="Эпох с has_artifact (отбраковано)")
    n_dipoles: int = Field(description="Строк в dipoles")


class SessionDetailOut(SessionSummaryOut):
    """Паспорт сессии (``GET /sessions/{id}``) + вход к мощностям эпох."""

    power_bands: list[str] = Field(
        default_factory=list,
        description=(
            "Ключи полос мощностей ``epochs`` (``settings.freq_bands``): "
            "колонка = «ключ + _power»"
        ),
    )


class EpochOut(BaseModel):
    """Эпоха сессии (``GET /sessions/{id}/epochs``): сетка + мощности полос."""

    session_id: str
    epoch_index: int
    start_time_sec: float | None = Field(
        default=None,
        description="Начало окна, с; None — сетка не перечислялась (дипольный прогон)",
    )
    duration_ms: float | None = None
    has_artifact: bool = Field(description="Эпоха отбракована аннотациями BAD_")
    powers: dict[str, float | None] = Field(
        default_factory=dict,
        description="Мощности по полосам (ключи freq_bands); None — не измерено (честный прочерк)",
    )


class DipoleOut(BaseModel):
    """Строка диполей сессии (``GET /sessions/{id}/dipoles``) для агрегатов Фазы 5."""

    session_id: str
    epoch_id: int | None = Field(
        default=None, description="FK на epochs.id (настоящая ссылка, F21)",
    )
    time_ms: float | None = None
    mni: list[float] | None = Field(
        default=None, description="[x, y, z] мм; None — MNI не считался",
    )
    amplitude_nam: float | None = None
    gof: float | None = None
    anatomical_roi: str | None = None
    brodmann_area: str | None = None
    freq_band: str | None = None
    method: str | None = Field(default=None, description="fast_grid | bem_fit | None (legacy)")


class SessionsPageOut(BaseModel):
    """Страница списка сессий: ``total`` честный (считается до limit/offset)."""

    total: int = Field(description="Всего строк под фильтрами")
    limit: int
    offset: int
    items: list[SessionSummaryOut] = Field(default_factory=list)


# ---------- read-API новой схемы (4.7, окончание): записи/прогоны/точки ----------


class RecordingSummaryOut(BaseModel):
    """Строка списка записей (``GET /recordings``, 4.7, окончание).

    Зеркало таблицы ``recordings`` (4.4, шаг ①) с счётчиками дочерних строк —
    кандидаты группового анализа вместо legacy ``GET /sessions``. Зеркало
    переживает реестр в памяти, поэтому список честен и после рестарта.
    """

    recording_id: str
    filename: str | None = None
    patient_alias: str | None = Field(
        default=None, description="Псевдоним пациента (PHI в БД не хранится, §8.4.3)",
    )
    n_channels: int | None = None
    sfreq: float | None = None
    duration_sec: float | None = None
    created_at: datetime | None = None
    accessed_at: datetime | None = None
    n_sessions: int = Field(description="Строк sessions (задачи UI + legacy)")
    n_analyses: int = Field(description="Прогонов пакета диполей (analyses)")
    n_report_runs: int = Field(description="Прогонов автоотчёта (report_runs)")


class RecordingsPageOut(BaseModel):
    """Страница записей: ``total`` честный (считается до limit/offset)."""

    total: int = Field(description="Всего строк recordings")
    limit: int
    offset: int
    items: list[RecordingSummaryOut] = Field(default_factory=list)


class AnalysisBandOut(BaseModel):
    """Полоса пакета прогона (``GET /analyses/{id}``: ``analysis_bands``)."""

    band_key: str | None = None
    band_hz_lo: float | None = None
    band_hz_hi: float | None = None
    state: str | None = Field(default=None, description="ok | empty (по числу точек)")
    n_points: int | None = None
    n_kd_passed: int | None = Field(
        default=None, description="Прошло КД; None — вердикт не оценивался (§8.4 п.5)",
    )
    n_errors: int | None = None
    moment_max_nam: float | None = Field(
        default=None, description="Максимум момента внутри полосы (базис КД)",
    )


class KdBasisOut(BaseModel):
    """Базис вердикта КД (§2.2 ``data-blocks``): максимум момента — в своей полосе."""

    moment_share_x: float | None = Field(
        default=None, description="Порог «доля от максимума поддиапазона»; None — не задан",
    )
    gof_min: float | None = Field(default=None, description="Порог GOF; None — не задан")
    moment_max_nam: float | None = Field(
        default=None, description="Максимум момента полосы, нА·м",
    )
    moment_basis: str | None = Field(
        default=None,
        description="Базис порога момента: «доля от максимума поддиапазона»",
    )
    gof_basis: str | None = Field(
        default=None, description="Базис порога GOF: «абсолютный» (доля дисперсии)",
    )


class DipolePointOut(BaseModel):
    """Точка пакета диполей (``GET /analyses/{id}/points``: ``dipole_points``).

    Одна строка = «эпоха × поддиапазон» (UNIQUE у write-API 4.4, шаг ③).
    Координаты — списки ``[x, y, z]``; ``None`` — честное «не считалось».
    """

    analysis_id: int
    band_key: str | None = None
    band_hz_lo: float | None = None
    band_hz_hi: float | None = None
    epoch_index: int | None = None
    peak_time_ms: float | None = Field(default=None, description="Пик момента внутри эпохи, мс")
    head_coords: list[float] | None = Field(default=None, description="[x, y, z] в системе головы, мм")
    mni_coords: list[float] | None = Field(
        default=None, description="[x, y, z] MNI, мм; None — наводки не было",
    )
    moment_dir: list[float] | None = Field(
        default=None,
        description="Единичное направление момента (знак стабилизирован вдоль траектории)",
    )
    amplitude_nam: float | None = None
    gof: float | None = None
    anatomical_structure: str | None = None
    brodmann_area: str | None = None
    method: str | None = Field(default=None, description="fast_grid | bem_fit")
    kd_passed: int | None = Field(
        default=None, description="1/0; None — «не оценено», пороги методики не заданы",
    )
    kd_basis: KdBasisOut | None = None
    refined: dict[str, Any] | None = Field(
        default=None, description="След точного уточнения (свободный JSON; сейчас не заполняется)",
    )


class AnalysisSummaryOut(BaseModel):
    """Строка списка прогонов пакета (``GET /analyses``, 4.7, окончание)."""

    id: int
    recording_id: str | None = None
    filename: str | None = None
    patient_alias: str | None = None
    kind: str | None = Field(default=None, description="fast_grid | bem_fit | refine")
    params_sig: str | None = Field(
        default=None, description="Отпечаток прогона (sha256 параметров + сетки + полос)",
    )
    created_at: datetime | None = None
    job_id: str | None = None
    epoch_length_ms: float | None = None
    grid_mm: float | None = None
    n_epochs_total: int | None = None
    n_epochs_used: int | None = None
    n_bands: int = Field(description="Строк analysis_bands")
    n_points: int = Field(description="Строк dipole_points")


class AnalysisDetailOut(AnalysisSummaryOut):
    """Паспорт прогона (``GET /analyses/{id}``) + полосы пакета."""

    reference: str | None = Field(default=None, description="Референс прогона")
    channels: list[str] | None = Field(
        default=None, description="Каналы записи на момент прогона",
    )
    sfreq: float | None = None
    warnings: list[str] | None = Field(
        default=None, description="Предупреждения прогона (§8.4.1: ничего не теряется)",
    )
    duration_sec_calc: float | None = None
    bands: list[AnalysisBandOut] = Field(default_factory=list)


class AnalysesPageOut(BaseModel):
    """Страница прогонов пакета: ``total`` честный (считается до limit/offset)."""

    total: int = Field(description="Всего строк под фильтрами")
    limit: int
    offset: int
    items: list[AnalysisSummaryOut] = Field(default_factory=list)


# ---------- готовность записей (раздел «БД»): стадии и параметры прогонов ----------


class ReadinessStageParamsOut(BaseModel):
    """Курируемая сводка параметров прогона стадии (``GET …/readiness``).

    ``sessions.params_json`` — свободный JSON разных dataclass'ов задач; наружу
    уходит **стабильный словарь** известных полей: чего в прогоне не было —
    ``None`` («не измерено»), а не 0. Группы полей: чистка/фильтр → нарезка
    эпох → диполи/полосы → автоотчёт → спектрограмма.
    """

    # — чистка и фильтр (препроцессинг) —
    filter_band_hz: list[float] | None = Field(
        default=None, description="Полоса фильтра [lo, hi] Гц; None — «без фильтра»",
    )
    notch_hz: float | None = Field(default=None, description="Сетевой фильтр, Гц")
    notch_harmonics: int | None = Field(default=None, description="Доп. гармоники notch")
    reference: str | None = Field(default=None, description="Референс (average и др.)")
    reference_channels: list[str] | None = Field(
        default=None, description="Каналы произвольного референса",
    )
    clean_method: str | None = Field(
        default=None, description="Метод чистки: none | ica | ssp",
    )
    ica_n_components: int | None = Field(
        default=None, description="Компонент ICA (0 — auto)",
    )
    interpolate_bads: bool | None = Field(
        default=None, description="Интерполяция bad-каналов",
    )
    bad_channels: list[str] | None = Field(default=None, description="Каналы «bad»")
    z_threshold: float | None = Field(default=None, description="Порог z-оценки детектора")
    pp_threshold_uv: float | None = Field(
        default=None, description="Порог амплитуды детектора, мкВ",
    )
    flat_line_uv: float | None = Field(
        default=None, description="Размах flat-line в окне, мкВ",
    )
    flat_line_ms: float | None = Field(default=None, description="Окно flat-line, мс")
    # — нарезка эпох —
    epoch_length_ms: float | None = Field(default=None, description="Длина эпохи, мс")
    epoch_mode: str | None = Field(
        default=None, description="Режим нарезки: fixed | events",
    )
    event_id: str | None = Field(default=None, description="Событие режима events")
    epoch_pre_ms: float | None = Field(default=None, description="Окно до события, мс")
    epoch_post_ms: float | None = Field(default=None, description="Окно после события, мс")
    n_epochs_total: int | None = Field(default=None, description="Эпох нарезано")
    n_epochs_used: int | None = Field(default=None, description="Эпох в расчёте")
    n_epochs_rejected: int | None = Field(default=None, description="Эпох отбраковано")
    # — диполи и полосы —
    grid_mm: float | None = Field(default=None, description="Шаг сетки поиска, мм")
    method: str | None = Field(default=None, description="Метод: fast_grid | bem_fit")
    freq_band: str | None = Field(
        default=None, description="Полоса фильтра прогона, «lo-hi» Гц",
    )
    n_dipoles: int | None = Field(
        default=None, description="Строк dipoles (дипольный прогон) или точек пакета",
    )
    bands: list[AnalysisBandOut] | None = Field(
        default=None, description="Полосы пакета (analysis_bands); None — пакет не считался",
    )
    # — автоотчёт —
    qc_status: str | None = Field(default=None, description="QC-статус прогона отчёта")
    good_data_percent: float | None = Field(
        default=None, description="Доля годных данных, %",
    )
    html_path: str | None = Field(
        default=None, description="HTML отчёта относительно cache_dir",
    )
    # — спектрограмма —
    channel: str | None = Field(default=None, description="Канал спектрограммы")
    window_ms: float | None = Field(default=None, description="Окно STFT, мс")
    overlap_pct: float | None = Field(default=None, description="Перекрытие окон, %")
    fmax_hz: float | None = Field(default=None, description="Верхняя частота, Гц")


class ReadinessRunOut(BaseModel):
    """Один прогон стадии в истории готовности (``runs`` карточки)."""

    job_id: str | None = None
    created_at: datetime | None = None
    params_sig: str | None = None
    params: ReadinessStageParamsOut | None = None


class ReadinessStageOut(BaseModel):
    """Сводка стадии готовности записи (строка страницы «БД»).

    ``state``: ``ready`` — записанный результат стадии есть, ``none`` — его нет.
    Хранится **один текущий результат на ключ** (18.12.2026): повторный расчёт
    заменяет прежний, поэтому ``n_runs`` — 0/1 (у стадии ``dipoles`` прогонов
    может быть больше: быстрый расчёт + уточнения отдельных эпох). ``runs`` —
    прогоны стадии (новые сверху): заполняется карточкой
    ``GET /recordings/{id}/readiness``, на странице — пусто.
    """

    stage: str = Field(
        description="Ключ стадии: preprocess | dipoles | package | report | spectrogram",
    )
    state: str = Field(description="ready | none")
    n_runs: int = Field(description="Прогонов стадии записано в БД")
    last_run_at: datetime | None = None
    job_id: str | None = None
    params_sig: str | None = Field(
        default=None, description="Отпечаток прогона (package/report)",
    )
    params: ReadinessStageParamsOut | None = Field(
        default=None, description="Параметры последнего прогона; None — прогонов нет",
    )
    runs: list[ReadinessRunOut] = Field(
        default_factory=list,
        description="История прогонов (карточка); на странице пусто",
    )


class RecordingReadinessOut(BaseModel):
    """Строка страницы готовности (``GET /recordings/readiness``, раздел «БД»).

    Паспорт записи (зеркало ``recordings``) + степень готовности
    ``readiness_ready`` из ``readiness_total`` записанных стадий и параметры
    последних прогонов каждой стадии.
    """

    recording_id: str
    filename: str | None = None
    patient_alias: str | None = Field(
        default=None, description="Псевдоним пациента (PHI в БД не хранится, §8.4.3)",
    )
    n_channels: int | None = None
    sfreq: float | None = None
    duration_sec: float | None = None
    created_at: datetime | None = None
    accessed_at: datetime | None = None
    readiness_ready: int = Field(description="Стадий с записанными результатами")
    readiness_total: int = Field(description="Всего стадий (сетка STAGES сервиса)")
    stages: list[ReadinessStageOut] = Field(default_factory=list)


class RecordingReadinessDetailOut(RecordingReadinessOut):
    """Карточка готовности (``GET /recordings/{id}/readiness``): в стадиях ``runs``."""


class RecordingsReadinessPageOut(BaseModel):
    """Страница готовности: ``total`` честный (считается до limit/offset)."""

    total: int = Field(description="Всего строк записей под фильтрами")
    limit: int
    offset: int
    items: list[RecordingReadinessOut] = Field(default_factory=list)


# --- Прогон по набору поддиапазонов (С1) и кластеры (С2) ---


class DipoleBatchPointOut(DipoleScanPointOut):
    """Точка пакета (B6): точка быстрого расчёта + вердикт КД полями точки."""

    kd_passed: bool | None = Field(
        default=None,
        description=(
            "КД (С0): момент ≥ доли максимума своей полосы И GOF ≥ порога; "
            "None — «не оценено» (пороги методики не заданы)"
        ),
    )


class DipoleBandRunOut(BaseModel):
    """Полоса прогона пакета (B7 ``per_band_status``) с её точками."""

    band_key: str = Field(description="Стабильный адрес полосы (п.6 dipoles.md)")
    label: str = Field(description="Подпись полосы для UI")
    band_hz: list[float] = Field(description="Границы полосы, Гц (производные от ключа)")
    state: str = Field(description="ok | empty | error")
    n_points: int
    n_kd_passed: int | None = Field(
        default=None, description="Прошли КД; None — вердикт не считался",
    )
    n_errors: int = Field(description="Число предупреждений полосы")
    moment_max_nam: float | None = Field(
        default=None,
        description="Максимум момента полосы, нА·м — база КД внутри полосы",
    )
    median_gof: float | None = Field(
        default=None,
        description=(
            "Медианный GOF полосы, 0..1; **только внутри полосы** — GOF между "
            "полосами не сравним (принцип 3 dipoles.md)"
        ),
    )
    kd_basis: KdBasisOut = Field(description="Базис КД полосы (С0)")
    n_epochs_total: int | None = None
    n_epochs_used: int | None = None
    bad_epoch_indexes: list[int] = Field(
        default_factory=list,
        description=(
            "Отброшенные эпохи полосы (сетка drop_log); у полос разные краевые "
            "буферы фильтра (BAD_edge), поэтому список свой у каждой полосы"
        ),
    )
    points: list[DipoleBatchPointOut] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)


class DipoleBandComparisonOut(BaseModel):
    """Строка сопоставления полос (С1): **только нормированные величины**.

    GOF между полосами не сравним (принцип 3 ``docs/rules/dipoles.md``) — в
    контракте его нет; кросс-полосной фильтр доверия — только ``median_riv``.
    """

    band_key: str
    label: str
    band_hz: list[float]
    n_points: int
    n_kd_passed: int | None = None
    kd_share: float | None = Field(
        default=None, description="Доля точек, прошедших КД (0..1)",
    )
    moment_share_median: float | None = Field(
        default=None,
        description="Медиана доли момента точки от максимума своей полосы (0..1)",
    )
    moment_share_p90: float | None = Field(
        default=None, description="90-й перцентиль той же доли (0..1)",
    )
    peak_time_median_ms: float | None = Field(
        default=None, description="Медиана моментов пика GFP внутри эпохи, мс",
    )
    median_riv: float | None = Field(
        default=None,
        description="Медианный RIV полосы — единственный кросс-полосной фильтр доверия (2.6)",
    )
    n_clusters: int = Field(default=0, description="Кластеров полосы (С2)")
    cluster_share: float | None = Field(
        default=None, description="Доля точек полосы, вошедших в кластеры (0..1)",
    )


class ClusterNameShareOut(BaseModel):
    """Строка «имя + доля» профиля признаков кластера."""

    name: str = Field(description="Имя (структура, поле, категория)")
    share: float = Field(description="Доля от известного состава, 0..1")


class ClusterFeaturesOut(BaseModel):
    """Профиль признаков кластера — исследовательский слой (29.10.2026).

    Характерные черты любого скопления данных: признаки **ищем сами**
    (эмпирические гипотезы, Принцип 2.2), это не входные пороги эксперта.
    Считается только измеренное; неизмерённое — ``None`` («не измерено»),
    никогда 0. Универсален для любых строк данных (`cluster_features.py`).
    """

    n_points: int = Field(description="Точек в кластере")
    share: float | None = Field(
        default=None,
        description="Доля кластера от выборки кластеризации (0..1); None — выборка не задана",
    )
    structure_share: list[ClusterNameShareOut] | None = Field(
        default=None,
        description="Топ-3 структур с долями (среди точек с определённой структурой)",
    )
    structure_entropy: float | None = Field(
        default=None,
        description=(
            "Нормированная энтропия состава 0..1: 0 — одна структура, "
            "1 — много равных; None — структуры не определены"
        ),
    )
    hemisphere_share: dict[str, float] | None = Field(
        default=None,
        description=(
            "Доли left/right/midline по знаку x MNI (x = 0 — срединная линия); "
            "None — координат не было"
        ),
    )
    moment_sum_nam: float | None = Field(
        default=None, description="Суммарный момент точек, нАм",
    )
    moment_mean_nam: float | None = Field(
        default=None, description="Средний момент, нАм",
    )
    moment_max_nam: float | None = Field(
        default=None, description="Максимальный момент, нАм",
    )
    gof_median: float | None = Field(
        default=None, description="Медиана GOF точек (внутри своего набора)",
    )
    gof_min: float | None = Field(default=None, description="Минимальный GOF точек")
    n_kd_evaluated: int = Field(
        default=0, description="Точек с вердиктом КД (остальные — «не оценено»)",
    )
    n_kd_passed: int = Field(default=0, description="Прошедших КД")
    kd_pass_share: float | None = Field(
        default=None,
        description=(
            "Доля прошедших КД среди оценённых (0..1); None — вердиктов нет "
            "(«не измерено»), не 0"
        ),
    )
    radius_rms_mm: float | None = Field(
        default=None, description="RMS-радиус точек от центроида, мм (компактность)",
    )


class DipoleClusterOut(BaseModel):
    """Кластер диполей прогона (С2, B8): геометрия + устойчивость по поддиапазонам."""

    band_key: str
    cluster_index: int = Field(description="Номер в полосе (крупные первыми)")
    centroid_mni: list[float] | None = Field(default=None, description="Центроид, MNI мм")
    n_points: int
    share: float = Field(description="Доля точек полосы в кластере (0..1)")
    volume_cm3: float | None = None
    density_per_cm3: float | None = Field(
        default=None, description="Плотность точек, 1/см³",
    )
    extent_mm: list[float] | None = Field(
        default=None, description="Протяжённость по осям x/y/z, мм",
    )
    top_structures: list[str] = Field(default_factory=list)
    top_brodmann: list[str] = Field(default_factory=list)
    features: ClusterFeaturesOut | None = Field(
        default=None,
        description="Профиль признаков кластера (ищем характерное сами); None — не считался",
    )
    n_bands_matched: int = Field(
        description="Устойчивость: в скольких полосах пакета найден кластер той же области",
    )
    band_share: float = Field(
        description="Доля этих полос от числа полос пакета (0..1)",
    )
    matched_band_keys: list[str] = Field(default_factory=list)


class ClusterParamsOut(BaseModel):
    """Паспорт кластеризации (С2): параметры в нормированных единицах + базис."""

    voxel_norm: float = Field(
        description="Размер вокселя как доля от диаметра области поиска (нормированные единицы)",
    )
    voxel_mm: float = Field(description="Тот же размер в мм (производная величина)")
    min_points: int
    connectivity: int = Field(description="Связность сетки (26)")
    basis: str = Field(description="Базис нормировки: share_of_search_sphere_diameter")
    basis_mm: float = Field(description="Диаметр области поиска, мм — нормировочная база")
    kd_filter: str | None = Field(
        default=None,
        description=(
            "Что ушло в кластеры: `kd_passed` — только прошедшие КД; "
            "None — пороги методики не заданы, взяты все точки"
        ),
    )


class DipoleBatchResult(BaseModel):
    """Результат задачи пакета поддиапазонов (``kind=dipole_batch``, С1/С2).

    **Набор результатов** одной сессии вместо одного: полосы со своими точками
    (ключ «эпоха × поддиапазон»), сопоставление по нормированным величинам и
    кластеры с устойчивостью по поддиапазонам. Одна длина эпохи на прогон (п.7).
    """

    recording_id: str
    method: str = Field(description="Метод расчёта: `fast_grid`")
    params_sig: str = Field(description="Отпечаток прогона (B7 fingerprint)")
    reference: str = "average"
    reference_channels: list[str] | None = None
    channels: list[str]
    sfreq: float | None = None
    epoch_length_ms: float = Field(description="Одна длина эпохи на весь прогон (п.7)")
    notch_hz: float | None = None
    grid_mm: float
    bands: list[DipoleBandRunOut] = Field(default_factory=list)
    comparison: list[DipoleBandComparisonOut] = Field(default_factory=list)
    clusters: list[DipoleClusterOut] = Field(default_factory=list)
    cluster_params: ClusterParamsOut
    warnings: list[str] = Field(default_factory=list)
    duration_sec_calc: float = 0.0


# --- Пакетная обработка архива (С8) ---


class ArchiveBatchItemOut(BaseModel):
    """Строка отчёта серии: одна запись каталога."""

    recording_id: str
    filename: str
    state: str = Field(
        description="processed — посчитана; error — ошибка; duplicate — дубль содержимого",
    )
    duplicate_of: str | None = Field(
        default=None,
        description="Какой записью уже посчитано это содержимое (sha256); None — не дубль",
    )
    n_points: int | None = Field(default=None, description="Точек по всем полосам")
    n_kd_passed: int | None = Field(
        default=None, description="Прошедших КД; None — вердикт не считался",
    )
    n_bands_ok: int | None = Field(default=None, description="Полос без ошибок")
    duration_sec: float = 0.0
    error: str | None = Field(default=None, description="Текст ошибки записи; None — не было")


class ArchiveBatchSummaryOut(BaseModel):
    """Итог серии: «обработано / ошибки / дубли» (``concept.md`` §6 С8)."""

    total: int
    processed: int
    errors: int
    duplicates: int


class ArchiveBatchResult(BaseModel):
    """Отчёт пакетной обработки архива (``kind=archive_batch``, С8).

    Серия прогонов пакета (С1) по каталогу записей: расчёты по **снимку
    параметров** (``params_sig``), запись в БД после каждой записи и построчный
    отчёт «обработано / ошибки / дубли». Одна упавшая запись не валит серию.
    """

    pipeline: str = Field(description="Чем посчитана серия: `dipole_batch`")
    params_sig: str = Field(description="Отпечаток снимка параметров серии")
    requested: list[str] = Field(description="Записи серии в порядке обхода")
    items: list[ArchiveBatchItemOut] = Field(default_factory=list)
    summary: ArchiveBatchSummaryOut
    warnings: list[str] = Field(default_factory=list)
    duration_sec_calc: float = 0.0


/**
 * Параметры раздела EDF: где живёт выбор пользователя и как понять, что
 * результат предподготовки устарел.
 *
 * Ключевое правило (`docs/ui.md`): правка параметра **ничего не запускает**.
 * Обработка стартует только по кнопке, которая вызывает `markStageApplied()` —
 * с этого момента параметры стадии и результат снова согласованы. До этого
 * панель и тулс-хедер показывают «параметры изменены, результат не пересчитан».
 *
 * **Стадии** (`RecalcStage`): фильтр/референс, поиск артефактов, нарезка эпох.
 * У каждой свой набор параметров (`STAGE_PARAM_KEYS`) и свой снимок результата,
 * поэтому пересчёт одной стадии не обесценивает две другие. Параметры
 * отображения (зум, шкала мкВ, видимость зон) расчёт не устаревают вовсе.
 *
 * В localStorage уходят только параметры (`params`), но не снимки результатов:
 * результат живёт на сервере и после перезагрузки страницы к нему нужен новый
 * запуск, поэтому «результат не рассчитан» — честное состояние.
 */
import { useMemo } from 'react'
import { create } from 'zustand'
import { persist } from 'zustand/middleware'
import type { MetaResponse } from '@/shared/api/types'
import type { SignalLayer } from '@/shared/api/types'
import type { ArtifactKind } from '@/shared/lib/artifacts'
import type { ChannelNaming } from '@/shared/lib/channelNaming'

// Контракт артефактов живёт в `shared/lib/artifacts.ts` (срез 2.6): цвета селектят
// и панель, и слои вьюера. Реэкспорт — чтобы раздел импортировал одно место.
export type { ArtifactKind } from '@/shared/lib/artifacts'
// Слой видимости — контракт API (`GET …/signals?layer=`); реэкспорт, чтобы
// разделы брали тип вместе с параметрами из одного места.
export type { SignalLayer } from '@/shared/api/types'
export {
  ARTIFACT_COLORS,
  ARTIFACT_KINDS,
  ARTIFACT_LABELS,
  ARTIFACT_SHORT_LABELS,
} from '@/shared/lib/artifacts'

/** Как масштабировать треки: одна шкала на все каналы или своя у каждого */
export type AmplitudeMode = 'shared' | 'per_channel'

/**
 * Варианты режима для контролов «Амплитуда»: секция «Отображение» панели опций
 * и переключатель в тулс-хедере раздела (правка 30.09.2026) — один источник
 * подписей, чтобы два контрола не разошлись.
 */
export const AMPLITUDE_MODE_OPTIONS: { value: AmplitudeMode; label: string; title: string }[] = [
  { value: 'shared', label: 'Общий', title: 'Одна шкала мкВ/дел для всех каналов' },
  { value: 'per_channel', label: 'Авто', title: 'Своя шкала у каждого канала' },
]

export type ReferenceMode = 'average' | 'custom'

/** Режим навигатора зума в шапке: листание окон или прыжки по номеру артефакта */
export type NavMode = 'window' | 'artifact'

/**
 * Варианты слоя видимости треков (шаг 2 плана «слои видимости», 27.09.2026).
 * Тип — `SignalLayer` (`shared/api/types.ts`, реэкспорт выше): параметр
 * **вне** `STAGE_PARAM_KEYS`, переключение слоя — отрисовка, расчёт не
 * запускается и не устаревает. Содержимое слоёв `cleaned`/`diff` собирается
 * сервером по параметрам стадии «Фильтр и референс» (`signalsPrepQuery`),
 * лениво и с собственным ETag.
 */
export const SIGNAL_LAYER_OPTIONS: { value: SignalLayer; label: string; title: string }[] = [
  {
    value: 'raw',
    label: 'Сырой',
    title: 'Исходный сигнал записи без обработки — пирамида вьюера (N14: вьюер намеренно сырой)',
  },
  {
    value: 'cleaned',
    label: 'После очистки',
    title:
      'Сигнал расчётов по текущим параметрам «Фильтр и референс»: полоса, notch, референс и очистка — то, что идёт в спектр и диполи',
  },
  {
    value: 'diff',
    label: 'Разница',
    title:
      'Вклад очистки на подготовленной базе: (без очистки) − (с очисткой) — что убрала ICA/SSP, гармоники notch и интерполяция bad-каналов',
  },
  {
    value: 'band',
    label: 'По полосе',
    title:
      'Персист подготовленного массива по именованной полосе (δ … γ-high, μ … ψ): то, что идёт в расчёт, но без очистки — ключ «запись + полоса + notch + референс», живёт на диске (Фаза B)',
  },
]

/** Метод артефактуальной очистки (стадия «Фильтр и референс», MNE-only) */
export type CleanMethod = 'none' | 'ica' | 'ssp'

/**
 * Режим нарезки эпох (N2/2.7): `fixed` — фиксированная длина (прежний),
 * `events` — окна вокруг событий записи (аннотации EDF+/маркеры, ERP).
 */
export type EpochMode = 'fixed' | 'events'

/** Baseline ERP-усреднения: «без коррекции» либо окно −200…0 мс от события */
export type ErpBaselineMode = 'none' | 'minus200'

export const CLEAN_METHOD_OPTIONS: { value: CleanMethod; label: string; title: string }[] = [
  { value: 'none', label: 'Нет', title: 'Без артефактуальной очистки' },
  { value: 'ica', label: 'ICA', title: 'ICA: удаление EOG/ECG-компонент (ica.apply), отчёт — сколько удалено' },
  { value: 'ssp', label: 'SSP', title: 'SSP: EOG-проекторы MNE. Экспериментально — проекторы необратимы' },
]

/** Единицы EDF: 'auto' — авто-детект масштаба на бэкенде (см. EDF_UNITS) */
export type EdfUnits = 'auto' | 'V' | 'mV' | 'uV'

/** Варианты единиц для селекта диалога паспорта сессии — один источник */
export const EDF_UNITS_OPTIONS: { value: EdfUnits; label: string }[] = [
  { value: 'auto', label: 'Авто (по масштабу файла)' },
  { value: 'V', label: 'Вольты (V)' },
  { value: 'mV', label: 'Милливольты (mV)' },
  { value: 'uV', label: 'Микровольты (µV)' },
]

export type FilterPresetId = 'band_1_40' | 'band_0_5_70' | 'none' | 'custom'

export type FilterPreset = {
  value: FilterPresetId
  label: string
  /** Границы полосы в Гц (нет — фильтр не применяется) */
  band?: [number, number]
}

export const FILTER_PRESETS: FilterPreset[] = [
  { value: 'band_1_40', label: '1–40 Гц (широкий)', band: [1, 40] },
  { value: 'band_0_5_70', label: '0.5–70 Гц (полный)', band: [0.5, 70] },
  { value: 'none', label: 'Без фильтра' },
  { value: 'custom', label: 'Свой диапазон' },
]

/** Дискретные уровни зума по времени: ×1 … ×16 (дробных нет — см. docs/ui.md) */
export const TIME_LEVELS = [1, 2, 4, 8, 16] as const
export const MAX_TIME_LEVEL = TIME_LEVELS.length - 1

/** Шкалы амплитуды для режима «общий масштаб», мкВ на деление */
export const AMPLITUDE_SCALES_UV = [10, 25, 50, 100, 200]

/**
 * Границы поля «Масштаб» (мкВ/дел): NumberField панели и заполнение значения
 * по клику по вертикальной шкале развёрнутого трека обязаны зажимать одно и то же.
 */
export const AMPLITUDE_SCALE_LIMITS = { min: 1, max: 1000 } as const

export type EdfParams = {
  /** Каналы, отображаемые в рабочей области (порядок — как в монтаже) */
  visibleChannels: string[]
  amplitudeMode: AmplitudeMode
  amplitudeScaleUv: number
  /** Уровень зума: индекс в TIME_LEVELS (0 = вся сессия) */
  timeLevel: number
  /** Режим навигатора зума: окно (листание) или «Навигация» по артефактам */
  navMode: NavMode
  /** Тип артефактов режима «Навигация» («по своим»); null — тип не выбран */
  navKind: ArtifactKind | null
  filterPreset: FilterPresetId
  customBand: [number, number]
  /** Частота notch-фильтра, Гц (0 — выключен) */
  notchHz: number
  reference: ReferenceMode
  zScoreThreshold: number
  peakToPeakUv: number
  flatLineUv: number
  flatLineMs: number
  /** Искать EOG-компоненты ICA при поиске артефактов (тяжёлая ветка, N8) */
  runIca: boolean
  /** Гармоники notch (0–4: 100/150/200/240 Гц для сети 50/60 Гц) */
  notchHarmonics: number
  /** Плохие каналы для интерполяции: имена через запятую («C3, T7») */
  badChannels: string
  /** Интерполировать bad-каналы (до ICA/SSP — по PDF «Артефакты ЭЭГ») */
  interpolateBads: boolean
  /** Метод артефактуальной очистки сигнала */
  cleanMethod: CleanMethod
  /** Число компонент ICA (0 — auto, MNE выберет сам) */
  icaNComponents: number
  /**
   * Отменённые зоны вклада чистки (шаг 2): серверные id `clean-N`. Входит в
   * `STAGE_PARAM_KEYS.filter` и в отпечаток слоёв `cleaned`/`diff`: смена
   * набора отмен делает результат стадии устаревшим (пересчёт — только
   * кнопкой).
   */
  cleanExcludeZoneIds: string[]
  epochLengthMs: number
  /** Режим нарезки эпох: фиксированная длина или окна вокруг событий (N2/2.7) */
  epochMode: EpochMode
  /** Описание события нарезки/ERP (режим events); '' — не выбрано */
  eventId: string
  /** Окно до события, мс (режим events; tmin = −pre/1000) */
  epochPreMs: number
  /** Окно после события, мс (режим events; tmax = +post/1000) */
  epochPostMs: number
  /** Слой событий записи во вьюере (отрисовка — расчёт не устаревает) */
  eventsLayer: boolean
  /** Трек ЧСС (пульс) внизу стека: отрисовка, расчёт не устаревает */
  heartRateTrack: boolean
  /** Слой видимости треков: отрисовка, расчёт не устаревает (см. SignalLayer) */
  signalLayer: SignalLayer
  /**
   * Ключ полосы слоя `band` (Фаза B): один из `freq_bands`/`functional_bands`
   * `/meta`. Отрисовка — вне `STAGE_PARAM_KEYS`, но входит в отпечаток кадров
   * слоя: смена полосы показывает «слой по прежним параметрам» и лениво
   * перезапрашивается.
   */
  signalBandKey: string
  /**
   * Схема подписей каналов: '10-10' — канонические имена (T7/T8, P7/P8),
   * '10-20' — классические (T3/T4, T5/T6). Только отрисовка — карта датчиков,
   * треки и селекты; вне `STAGE_PARAM_KEYS`, запросы и расчёт используют
   * канонические имена (`shared/lib/channelNaming.ts`).
   */
  channelNaming: ChannelNaming
  /** Канал графика ERP (просмотр результата); '' — первый видимый */
  erpChannel: string
  /** Baseline ERP-усреднения */
  erpBaseline: ErpBaselineMode
  artifactVisibility: Record<ArtifactKind, boolean>
  epochBoundaries: boolean
  droppedEpochsHatched: boolean
}

export const EDF_PARAM_DEFAULTS: EdfParams = {
  visibleChannels: [],
  amplitudeMode: 'shared',
  amplitudeScaleUv: 50,
  timeLevel: 0,
  navMode: 'window',
  navKind: null,
  filterPreset: 'band_1_40',
  customBand: [1, 40],
  notchHz: 0,
  reference: 'average',
  zScoreThreshold: 5,
  peakToPeakUv: 100,
  // Дефолт совпадает с backend (config.flat_line_threshold_uv): размах
  // в окне 100 мс, а не абсолютная амплитуда (N7/F20). /meta уточняет.
  flatLineUv: 1,
  flatLineMs: 200,
  // ICA-ветка детекции тяжёлая — только по явному включению (как на бэкенде)
  runIca: false,
  notchHarmonics: 0,
  badChannels: '',
  interpolateBads: false,
  cleanMethod: 'none',
  icaNComponents: 0,
  // Отмены зон вклада чистки: пусто — чистка целиком применяется (шаг 2)
  cleanExcludeZoneIds: [],
  epochLengthMs: 2000,
  // Событийный режим (N2/2.7): окна вокруг событий записи, ERP
  epochMode: 'fixed',
  eventId: '',
  epochPreMs: 200,
  epochPostMs: 800,
  eventsLayer: true,
  // Трек ЧСС показываем сразу, когда стадия artifacts извлекла ритм; сам ряд
  // приходит со стадией, здесь — только видимость (ключ отрисовки)
  heartRateTrack: true,
  // Три слоя видимости: по умолчанию сырая пирамида (N14)
  signalLayer: 'raw',
  // Полоса слоя «По полосе»: alpha — самая частая рабочая полоса; ключи
  // стабильны (фаза A), а список пунктов приходит из /meta
  signalBandKey: 'alpha',
  // Подписи отведений: канонические имена (10-10) — дефолт, переключение в
  // блоке «Каналы» — отрисовка без пересчёта
  channelNaming: '10-10',
  erpChannel: '',
  erpBaseline: 'minus200',
  artifactVisibility: {
    zscore_outlier: true,
    peak_to_peak: true,
    flat_line: true,
    clipping: true,
    break: true,
    electrode_pop: true,
    muscle_emg: true,
    line_noise: true,
    ocular: true,
    ecg: true,
    ica_eog: true,
  },
  epochBoundaries: true,
  droppedEpochsHatched: true,
}

/**
 * Дефолты из `/api/v1/meta`: пороги, длины эпох и стандартные каналы берутся
 * из конфигурации сервера (`backend/.env`), а не дублируются в UI.
 */
export function edfParamsFromMeta(meta: MetaResponse | null | undefined): EdfParams {
  if (!meta) return { ...EDF_PARAM_DEFAULTS }

  const lengths = meta.epoch_lengths_ms ?? []
  // 2000 мс — привычная длина эпохи для дипольного анализа; иначе максимальная.
  const epochLengthMs = lengths.includes(2000)
    ? 2000
    : (lengths[lengths.length - 1] ?? EDF_PARAM_DEFAULTS.epochLengthMs)

  return {
    ...EDF_PARAM_DEFAULTS,
    visibleChannels: [...meta.standard_channels],
    zScoreThreshold: meta.artifact_thresholds.z_score_threshold,
    peakToPeakUv: meta.artifact_thresholds.peak_to_peak_threshold_uv,
    flatLineUv: meta.artifact_thresholds.flat_line_threshold_uv,
    flatLineMs: meta.artifact_thresholds.flat_line_min_duration_ms,
    epochLengthMs,
  }
}

/**
 * Стадии предподготовки. У каждой — свой набор параметров и свой снимок
 * результата: пересчёт фильтра не обесценивает найденные артефакты.
 */
export type RecalcStage = 'filter' | 'artifacts' | 'epochs'

export const RECALC_STAGES: RecalcStage[] = ['filter', 'artifacts', 'epochs']

export const RECALC_STAGE_LABELS: Record<RecalcStage, string> = {
  filter: 'Фильтр и референс',
  artifacts: 'Поиск артефактов',
  epochs: 'Нарезка эпох',
}

/**
 * Параметры каждой стадии. Зум, шкала мкВ, видимость зон и **слой сигнала**
 * (`signalLayer`) сюда не входят: это отрисовка, а не расчёт. Выбор каналов —
 * исключение: при референсе «по каналам» он меняет результат фильтрации,
 * поэтому относится к стадии «фильтр».
 */
export const STAGE_PARAM_KEYS: Record<RecalcStage, (keyof EdfParams)[]> = {
  filter: [
    'filterPreset', 'customBand', 'notchHz', 'reference', 'visibleChannels',
    'notchHarmonics', 'badChannels', 'interpolateBads', 'cleanMethod', 'icaNComponents',
    // Отменённые зоны — параметр сигнала стадии (шаг 2): меняют prepared-сигнал
    'cleanExcludeZoneIds',
  ],
  artifacts: ['zScoreThreshold', 'peakToPeakUv', 'flatLineUv', 'flatLineMs', 'runIca'],
  // Пороги детекции — тоже вход нарезки: стадия «эпохи» пересчитывает детекцию
  // для BAD_-пометок, и правка порога обязана помечать устаревшими обе стадии.
  // Режим «по событиям» и его окно — параметры этой же стадии (N2/2.7):
  // `eventsLayer`/`erpChannel`/`erpBaseline` сюда не входят — это отрисовка и
  // параметры отдельной задачи ERP, нарезку они не устаревляют.
  epochs: [
    'epochLengthMs', 'epochMode', 'eventId', 'epochPreMs', 'epochPostMs',
    'zScoreThreshold', 'peakToPeakUv', 'flatLineUv', 'flatLineMs', 'runIca',
  ],
}

/** Состояние стадии: не считалась / параметры изменились / результат актуален. */
export type EdfStageState = 'not_run' | 'stale' | 'ready'

/** Снимки результатов по стадиям: null — стадия ещё не рассчитывалась. */
export type EdfStageSnapshot = Record<RecalcStage, string | null>

export function emptyStageSnapshot(): EdfStageSnapshot {
  return { filter: null, artifacts: null, epochs: null }
}

/** Сериализованный снимок параметров стадии — сравнение без глубокого equals. */
export function stageSignature(params: EdfParams, stage: RecalcStage): string {
  return JSON.stringify(STAGE_PARAM_KEYS[stage].map((key) => params[key]))
}

export function stageStateOf(
  params: EdfParams,
  snapshot: EdfStageSnapshot,
  stage: RecalcStage,
): EdfStageState {
  const applied = snapshot[stage]
  if (!applied) return 'not_run'
  return applied === stageSignature(params, stage) ? 'ready' : 'stale'
}

export function stageStatesOf(
  params: EdfParams,
  snapshot: EdfStageSnapshot,
): Record<RecalcStage, EdfStageState> {
  return {
    filter: stageStateOf(params, snapshot, 'filter'),
    artifacts: stageStateOf(params, snapshot, 'artifacts'),
    epochs: stageStateOf(params, snapshot, 'epochs'),
  }
}

/** Сводка готовности перерасчёта: одна строка для панели и сегменты прогресс-бара. */
export type EdfRecalcStatus = {
  states: Record<RecalcStage, EdfStageState>
  ready: number
  stale: number
  notRun: number
  total: number
  tone: 'neutral' | 'ok' | 'warn'
  text: string
}

export function recalcStatusFrom(states: Record<RecalcStage, EdfStageState>): EdfRecalcStatus {
  const total = RECALC_STAGES.length
  const values = RECALC_STAGES.map((stage) => states[stage])
  const ready = values.filter((value) => value === 'ready').length
  const stale = values.filter((value) => value === 'stale').length
  const notRun = values.filter((value) => value === 'not_run').length

  if (ready === total) {
    return { states, ready, stale, notRun, total, tone: 'ok', text: 'Результат соответствует параметрам' }
  }
  if (stale > 0) {
    return {
      states,
      ready,
      stale,
      notRun,
      total,
      tone: 'warn',
      text: 'Параметры изменены — результат не пересчитан',
    }
  }
  if (ready === 0) {
    return { states, ready, stale, notRun, total, tone: 'neutral', text: 'Результат не рассчитан' }
  }
  return {
    states,
    ready,
    stale,
    notRun,
    total,
    tone: 'warn',
    text: `Результат неполный: пересчитано ${ready} из ${total} стадий`,
  }
}

export type EdfParamsState = {
  /** Текущий выбор пользователя (то, что видно в панели) */
  params: EdfParams
  /** Каналы записи, доступные для выбора (пустой — запись не загружена) */
  availableChannels: string[]
  /**
   * Владелец `availableChannels`: id записи (или `'demo'`). Правка 19.12.2026:
   * выбор каналов принадлежит записи. Пока он жил только в `params` (который
   * персистится в localStorage), выбор прежней записи молча переносился на
   * следующую: после записи с 10 каналами во всех следующих оставалось по 10
   * видимых треков (ручная проверка, 19.12.2026).
   */
  channelsRecordingId: string | null
  /** Снимки результатов по стадиям (null — стадия ещё не рассчитывалась) */
  stageApplied: EdfStageSnapshot
  setParams: (patch: Partial<EdfParams>) => void
  /**
   * Каналы новой записи. `recordingId` — её id: у **другой** записи выбор
   * сбрасывается на все её каналы, повторное открытие той же сохраняет выбор
   * пользователя. Без id (демо, тесты) выбор тоже сбрасывается — «показываем
   * все каналы».
   */
  setAvailableChannels: (channels: string[], recordingId?: string | null) => void
  toggleChannel: (name: string) => void
  setAllChannels: (visible: boolean) => void
  /** Сброс к значениям сервера (пороги/эпохи из `/meta`) */
  resetToDefaults: (meta?: MetaResponse | null) => void
  /** Фиксирует, что стадия рассчитана именно с текущими параметрами */
  markStageApplied: (stage: RecalcStage, signature?: string) => void
  /** Все стадии рассчитаны (полная предподготовка одной задачей) */
  markApplied: () => void
  /** Забыть результат одной стадии или всех (при открытии другой записи) */
  clearApplied: (stage?: RecalcStage) => void
  /**
   * Показать/скрыть тип артефакта в слоях вьюера. Параметр отрисовки: расчёт
   * не устаревает и запросов не делает (легенда в панели и в шапке вьюера).
   */
  toggleArtifactVisibility: (kind: ArtifactKind) => void
  /**
   * Тумблер режима навигатора: окно ↔ «Навигация» **по артефактам типа `kind`**
   * (меню пиуль легенды). Галочка — только у пилюли своего типа: клик по своей
   * выключает режим, по чужой — переключает навигацию на её артефакты.
   */
  toggleNavMode: (kind: ArtifactKind) => void
}

export const useEdfParams = create<EdfParamsState>()(
  persist(
    (set) => ({
      params: { ...EDF_PARAM_DEFAULTS },
      availableChannels: [],
      channelsRecordingId: null,
      stageApplied: emptyStageSnapshot(),
      setParams: (patch) => set((state) => ({ params: { ...state.params, ...patch } })),
      setAvailableChannels: (channels, recordingId = null) =>
        set((state) => {
          // Выбор каналов принадлежит записи (правка 19.12.2026): у новой
          // записи показываем все её каналы, иначе выбор прежней записи молча
          // скрывал бы часть монтажа («во всех записях по 10 каналов»).
          const sameRecording =
            recordingId !== null && recordingId === state.channelsRecordingId
          const known = new Set(channels)
          const kept = state.params.visibleChannels.filter((name) => known.has(name))
          return {
            availableChannels: channels,
            channelsRecordingId: recordingId,
            params: {
              ...state.params,
              visibleChannels: sameRecording && kept.length ? kept : [...channels],
            },
          }
        }),
      toggleChannel: (name) =>
        set((state) => {
          const selected = state.params.visibleChannels.includes(name)
          return {
            params: {
              ...state.params,
              visibleChannels: selected
                ? state.params.visibleChannels.filter((item) => item !== name)
                : [...state.params.visibleChannels, name],
            },
          }
        }),
      setAllChannels: (visible) =>
        set((state) => ({
          params: {
            ...state.params,
            visibleChannels: visible ? [...state.availableChannels] : [],
          },
        })),
      resetToDefaults: (meta) =>
        set((state) => {
          const next = edfParamsFromMeta(meta)
          const known = new Set(state.availableChannels)
          return {
            params: {
              ...next,
              visibleChannels: state.availableChannels.length
                ? next.visibleChannels.filter((name) => known.has(name))
                : next.visibleChannels,
            },
          }
        }),
      markStageApplied: (stage, signature) =>
        set((state) => ({
          stageApplied: {
            ...state.stageApplied,
            // Подпись можно передать явно: задача могла считаться по параметрам,
            // которые пользователь успел изменить, пока она выполнялась.
            [stage]: signature ?? stageSignature(state.params, stage),
          },
        })),
      markApplied: () =>
        set((state) => {
          const next = { ...state.stageApplied }
          for (const stage of RECALC_STAGES) next[stage] = stageSignature(state.params, stage)
          return { stageApplied: next }
        }),
      clearApplied: (stage) =>
        set((state) =>
          stage
            ? { stageApplied: { ...state.stageApplied, [stage]: null } }
            : { stageApplied: emptyStageSnapshot() },
        ),
      toggleArtifactVisibility: (kind) =>
        set((state) => ({
          params: {
            ...state.params,
            artifactVisibility: {
              ...state.params.artifactVisibility,
              [kind]: !state.params.artifactVisibility[kind],
            },
          },
        })),
      toggleNavMode: (kind) =>
        set((state) => {
          const active = state.params.navMode === 'artifact' && state.params.navKind === kind
          return {
            params: {
              ...state.params,
              navMode: active ? 'window' : 'artifact',
              navKind: active ? null : kind,
            },
          }
        }),
    }),
    {
      name: 'diplock.edf',
      // Результат расчёта не переживает перезагрузку — храним только параметры.
      partialize: (state) => ({ params: state.params }),
      // Старые сохранённые параметры дополняем новыми ключами дефолтов,
      // иначе после обновления UI часть полей окажется undefined.
      merge: (persisted, current) => {
        const stored = (persisted ?? {}) as { params?: Partial<EdfParams> }
        const storedParams = stored.params ?? {}
        return {
          ...current,
          // Снимки результатов не переживают перезагрузку — берём из дефолтов,
          // а не из возможного мусора в localStorage.
          stageApplied: emptyStageSnapshot(),
          params: {
            ...current.params,
            ...storedParams,
            artifactVisibility: {
              ...current.params.artifactVisibility,
              ...(storedParams.artifactVisibility ?? {}),
            },
          },
        }
      },
    },
  ),
)

/** Текущие параметры (подписка на изменения). */
export function useEdfParamsValue(): EdfParams {
  return useEdfParams((state) => state.params)
}

/**
 * Текущая схема подписей каналов (`shared/lib/channelNaming.ts`): переключается
 * селектом «Имена» в блоке «Каналы» панели EDF и применяется во всех подписях
 * UI — карте датчиков, треках и селектах. Канонические имена не меняются.
 */
export function useChannelNaming(): ChannelNaming {
  return useEdfParams((state) => state.params.channelNaming)
}

/** Сводка готовности перерасчёта: состояния стадий + текст и тон для панели. */
export function useEdfRecalcStatus(): EdfRecalcStatus {
  const params = useEdfParams((state) => state.params)
  const snapshot = useEdfParams((state) => state.stageApplied)
  return useMemo(() => recalcStatusFrom(stageStatesOf(params, snapshot)), [params, snapshot])
}

/**
 * Готовность конкретной стадии: пересчитана ли она и не устарела ли.
 * Кнопка перерасчёта активна при непустом `needsRecalc`.
 */
export function useEdfStageState(stage: RecalcStage): {
  state: EdfStageState
  needsRecalc: boolean
} {
  const params = useEdfParams((state) => state.params)
  const snapshot = useEdfParams((state) => state.stageApplied)
  const state = stageStateOf(params, snapshot, stage)
  return { state, needsRecalc: state !== 'ready' }
}

/** Есть ли хоть одна стадия, которую надо пересчитать (для кнопки «всё»). */
export function useEdfNeedsRecalc(): boolean {
  const status = useEdfRecalcStatus()
  return status.ready !== status.total
}

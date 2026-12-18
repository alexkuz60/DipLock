/** Тесты слоя параметров EDF: дефолты из /meta, выбор каналов, стадии перерасчёта. */
import { beforeEach, describe, expect, it } from 'vitest'
import {
  EDF_PARAM_DEFAULTS,
  RECALC_STAGES,
  SIGNAL_LAYER_OPTIONS,
  STAGE_PARAM_KEYS,
  edfParamsFromMeta,
  emptyStageSnapshot,
  recalcStatusFrom,
  stageSignature,
  stageStateOf,
  stageStatesOf,
  useEdfParams,
  type EdfParams,
  type RecalcStage,
} from '@/shared/state/edfParams'
import { metaFixture } from '@/test/fixtures'

function resetStore(): void {
  localStorage.clear()
  useEdfParams.setState({
    params: { ...EDF_PARAM_DEFAULTS },
    availableChannels: [],
    channelsRecordingId: null,
    stageApplied: emptyStageSnapshot(),
  })
}

/** Состояние стадии по текущим параметрам стора. */
function stageState(stage: RecalcStage): string {
  const { params, stageApplied } = useEdfParams.getState()
  return stageStateOf(params, stageApplied, stage)
}

describe('слой параметров EDF', () => {
  beforeEach(resetStore)

  it('берёт пороги, длину эпохи и каналы из /meta', () => {
    const params = edfParamsFromMeta(metaFixture)

    expect(params.zScoreThreshold).toBe(5)
    expect(params.peakToPeakUv).toBe(100)
    expect(params.flatLineUv).toBe(1)
    expect(params.flatLineMs).toBe(200)
    expect(params.epochLengthMs).toBe(2000)
    expect(params.visibleChannels).toEqual(metaFixture.standard_channels)
    // Трек ЧСС — отрисовка: включён по умолчанию (ряд придёт со стадией artifacts)
    expect(params.heartRateTrack).toBe(true)
  })

  it('без meta возвращает статические дефолты', () => {
    expect(edfParamsFromMeta(null)).toEqual(EDF_PARAM_DEFAULTS)
    expect(edfParamsFromMeta(undefined)).toEqual(EDF_PARAM_DEFAULTS)
  })

  it('setParams меняет только переданные поля', () => {
    useEdfParams.getState().setParams({ notchHz: 50 })

    const params = useEdfParams.getState().params
    expect(params.notchHz).toBe(50)
    expect(params.zScoreThreshold).toBe(EDF_PARAM_DEFAULTS.zScoreThreshold)
    expect(params.epochLengthMs).toBe(EDF_PARAM_DEFAULTS.epochLengthMs)
  })

  it('выбор каналов принадлежит записи: та же запись сохраняет выбор, другая — все каналы', () => {
    const store = useEdfParams.getState()

    store.setAvailableChannels(['Fp1', 'Fp2', 'C3'], 'rec-1')
    expect(useEdfParams.getState().params.visibleChannels).toEqual(['Fp1', 'Fp2', 'C3'])

    useEdfParams.getState().toggleChannel('C3')
    expect(useEdfParams.getState().params.visibleChannels).toEqual(['Fp1', 'Fp2'])

    // Та же запись (повторное открытие/догрузка паспорта) — выбор не теряется
    useEdfParams.getState().setAvailableChannels(['Fp1', 'Fp2', 'C3'], 'rec-1')
    expect(useEdfParams.getState().params.visibleChannels).toEqual(['Fp1', 'Fp2'])

    // Другая запись с теми же каналами — показываем все её каналы, а не
    // унаследованный выбор прежней (правка 19.12.2026: иначе после записи с
    // 10 каналами во всех следующих оставалось по 10 видимых треков)
    useEdfParams.getState().setAvailableChannels(['Fp1', 'Fp2', 'C3'], 'rec-2')
    expect(useEdfParams.getState().params.visibleChannels).toEqual(['Fp1', 'Fp2', 'C3'])

    // Другая запись без выбранных каналов — показываем доступные
    useEdfParams.getState().setAvailableChannels(['F4', 'C4'], 'rec-3')
    expect(useEdfParams.getState().params.visibleChannels).toEqual(['F4', 'C4'])
  })

  it('запись с 10 каналами не урезает выбор следующей записи (регрессия 19.12.2026)', () => {
    const store = useEdfParams.getState()
    const ten = ['Fp1', 'Fp2', 'F3', 'F4', 'C3', 'C4', 'P3', 'P4', 'O1', 'O2']
    const eighteen = [
      'F3', 'F4', 'C3', 'C4', 'P3', 'P4', 'O1', 'O2',
      'F7', 'F8', 'T7', 'T8', 'P7', 'P8', 'Fz', 'Cz', 'Pz', 'Oz',
    ]

    store.setAvailableChannels(ten, 'rec-ten')
    expect(useEdfParams.getState().params.visibleChannels).toEqual(ten)

    // Следующая запись открывается целиком, а не пересечением с прежним выбором
    useEdfParams.getState().setAvailableChannels(eighteen, 'rec-eighteen')
    expect(useEdfParams.getState().params.visibleChannels).toEqual(eighteen)
    expect(useEdfParams.getState().channelsRecordingId).toBe('rec-eighteen')
  })

  it('setAllChannels включает и выключает все каналы записи', () => {
    useEdfParams.getState().setAvailableChannels(['Fp1', 'Fp2'])
    useEdfParams.getState().setAllChannels(false)
    expect(useEdfParams.getState().params.visibleChannels).toEqual([])

    useEdfParams.getState().setAllChannels(true)
    expect(useEdfParams.getState().params.visibleChannels).toEqual(['Fp1', 'Fp2'])
  })

  it('resetToDefaults возвращает значения сервера и пересекает каналы с записью', () => {
    useEdfParams.getState().setAvailableChannels(['Fp1', 'Fp2'])
    useEdfParams.getState().setParams({ notchHz: 60, zScoreThreshold: 12, epochLengthMs: 500 })

    useEdfParams.getState().resetToDefaults(metaFixture)

    const params = useEdfParams.getState().params
    expect(params.notchHz).toBe(EDF_PARAM_DEFAULTS.notchHz)
    expect(params.zScoreThreshold).toBe(5)
    expect(params.epochLengthMs).toBe(2000)
    // Каналы, которых нет в записи, в выбор не попадают
    expect(params.visibleChannels).toEqual(['Fp1', 'Fp2'])
  })

  it('снимок стадии делает её актуальной, правка её параметра — устаревшей', () => {
    useEdfParams.getState().setAvailableChannels(['Fp1'])
    expect(stageState('filter')).toBe('not_run')

    useEdfParams.getState().markStageApplied('filter')

    expect(stageState('filter')).toBe('ready')
    // Соседние стадии пересчёт фильтра не «подтягивает»
    expect(stageState('artifacts')).toBe('not_run')
    expect(stageState('epochs')).toBe('not_run')

    useEdfParams.getState().setParams({ notchHz: 50 })
    expect(stageState('filter')).toBe('stale')
    expect(stageState('artifacts')).toBe('not_run')
  })

  it('markApplied отмечает все стадии, clearApplied(stage) — только одну', () => {
    useEdfParams.getState().markApplied()
    expect(RECALC_STAGES.map(stageState)).toEqual(['ready', 'ready', 'ready'])

    useEdfParams.getState().clearApplied('artifacts')
    expect(stageState('filter')).toBe('ready')
    expect(stageState('artifacts')).toBe('not_run')

    useEdfParams.getState().clearApplied()
    expect(RECALC_STAGES.map(stageState)).toEqual(['not_run', 'not_run', 'not_run'])
  })

  it('параметры отрисовки не устаревают расчёт', () => {
    useEdfParams.getState().markApplied()

    useEdfParams.getState().setParams({
      timeLevel: 3,
      amplitudeMode: 'per_channel',
      amplitudeScaleUv: 100,
      epochBoundaries: false,
      droppedEpochsHatched: false,
      artifactVisibility: { ...EDF_PARAM_DEFAULTS.artifactVisibility, ica_eog: false },
    })

    const status = recalcStatusFrom(
      stageStatesOf(useEdfParams.getState().params, useEdfParams.getState().stageApplied),
    )
    expect(status.stale).toBe(0)
    expect(status.ready).toBe(3)
    expect(status.text).toBe('Результат соответствует параметрам')
  })

  it('сводка различает «не рассчитан», «неполный» и «устаревший» результат', () => {
    const notRun = recalcStatusFrom({ filter: 'not_run', artifacts: 'not_run', epochs: 'not_run' })
    expect(notRun.tone).toBe('neutral')
    expect(notRun.text).toBe('Результат не рассчитан')

    const partial = recalcStatusFrom({ filter: 'ready', artifacts: 'not_run', epochs: 'not_run' })
    expect(partial.text).toBe('Результат неполный: пересчитано 1 из 3 стадий')

    const stale = recalcStatusFrom({ filter: 'stale', artifacts: 'ready', epochs: 'ready' })
    expect(stale.tone).toBe('warn')
    expect(stale.text).toBe('Параметры изменены — результат не пересчитан')
  })

  it('подпись стадии реагирует на каждый свой параметр и не реагирует на чужие', () => {
    const base = { ...EDF_PARAM_DEFAULTS }
    const variants: Record<RecalcStage, Partial<EdfParams>[][]> = {
      filter: [
        [{ filterPreset: 'none' }],
        [{ customBand: [2, 30] }],
        [{ notchHz: 50 }],
        [{ reference: 'custom' }],
        [{ visibleChannels: ['Fp1'] }],
        // Отменённая зона вклада чистки — параметр сигнала стадии (шаг 2)
        [{ cleanExcludeZoneIds: ['clean-1'] }],
      ],
      artifacts: [
        [{ zScoreThreshold: 7 }],
        [{ peakToPeakUv: 120 }],
        [{ flatLineUv: 3 }],
        [{ flatLineMs: 300 }],
        [{ runIca: true }],
      ],
      epochs: [[{ epochLengthMs: 1000 }]],
    }

    for (const stage of RECALC_STAGES) {
      // Каждый «свой» параметр меняет подпись стадии
      for (const variant of variants[stage]) {
        expect(stageSignature({ ...base, ...variant[0] }, stage)).not.toBe(
          stageSignature(base, stage),
        )
      }
    }

    // Чужие параметры подпись не меняют: пороги артефактов не влияют на эпохи и т.д.
    expect(stageSignature({ ...base, zScoreThreshold: 9 }, 'filter')).toBe(
      stageSignature(base, 'filter'),
    )
    expect(stageSignature({ ...base, epochLengthMs: 500 }, 'artifacts')).toBe(
      stageSignature(base, 'artifacts'),
    )
    expect(stageSignature({ ...base, filterPreset: 'none' }, 'epochs')).toBe(
      stageSignature(base, 'epochs'),
    )
  })

  it('каждая стадия описана своим набором ключей параметров', () => {
    for (const stage of RECALC_STAGES) {
      expect(STAGE_PARAM_KEYS[stage].length).toBeGreaterThan(0)
      // Параметры отрисовки в расчёте не участвуют
      expect(STAGE_PARAM_KEYS[stage]).not.toContain('timeLevel')
      expect(STAGE_PARAM_KEYS[stage]).not.toContain('amplitudeScaleUv')
    }
    // ICA-ветка детекции (N8) — параметр стадии «артефакты», а не отрисовки
    expect(STAGE_PARAM_KEYS.artifacts).toContain('runIca')
    expect(EDF_PARAM_DEFAULTS.runIca).toBe(false)
  })

  it('событийный режим — параметры стадии «эпохи», слой событий — отрисовка (N2/2.7)', () => {
    // Режим и окно вокруг события меняют нарезку — стадия устаревает
    expect(STAGE_PARAM_KEYS.epochs).toContain('epochMode')
    expect(STAGE_PARAM_KEYS.epochs).toContain('eventId')
    expect(STAGE_PARAM_KEYS.epochs).toContain('epochPreMs')
    expect(STAGE_PARAM_KEYS.epochs).toContain('epochPostMs')
    // Слой событий и параметры ERP — отрисовка/другая задача, нарезку не трогают
    expect(STAGE_PARAM_KEYS.epochs).not.toContain('eventsLayer')
    expect(STAGE_PARAM_KEYS.epochs).not.toContain('erpChannel')
    expect(STAGE_PARAM_KEYS.epochs).not.toContain('erpBaseline')
    expect(EDF_PARAM_DEFAULTS.epochMode).toBe('fixed')
    expect(EDF_PARAM_DEFAULTS.eventsLayer).toBe(true)
  })

  it('слой сигнала — отрисовка: по умолчанию сырой и вне STAGE_PARAM_KEYS (шаг 2 плана)', () => {
    expect(EDF_PARAM_DEFAULTS.signalLayer).toBe('raw')
    for (const stage of RECALC_STAGES) {
      expect(STAGE_PARAM_KEYS[stage]).not.toContain('signalLayer')
    }
    // Переключение слоя не помечает ни одну стадию устаревшей
    useEdfParams.getState().markApplied()
    useEdfParams.getState().setParams({ signalLayer: 'cleaned' })
    expect(stageState('filter')).toBe('ready')
    expect(stageState('artifacts')).toBe('ready')
    expect(stageState('epochs')).toBe('ready')
    expect(useEdfParams.getState().params.signalLayer).toBe('cleaned')
  })

  it('полоса слоя band (Фаза B) — отрисовка: дефолт alpha, вне STAGE_PARAM_KEYS', () => {
    // Четыре слоя: сырой/очистка/разница + персист по полосе
    expect(SIGNAL_LAYER_OPTIONS.map((option) => option.value)).toEqual([
      'raw', 'cleaned', 'diff', 'band',
    ])
    expect(EDF_PARAM_DEFAULTS.signalBandKey).toBe('alpha')
    for (const stage of RECALC_STAGES) {
      expect(STAGE_PARAM_KEYS[stage]).not.toContain('signalBandKey')
    }
    // Смена полосы не устаревает стадии — это отрисовка слоя
    useEdfParams.getState().markApplied()
    useEdfParams.getState().setParams({ signalBandKey: 'mu' })
    expect(stageState('filter')).toBe('ready')
    expect(stageState('epochs')).toBe('ready')
  })

  it('схема имён каналов (10-10/10-20) — отрисовка: дефолт 10-10, вне STAGE_PARAM_KEYS', () => {
    expect(EDF_PARAM_DEFAULTS.channelNaming).toBe('10-10')
    for (const stage of RECALC_STAGES) {
      expect(STAGE_PARAM_KEYS[stage]).not.toContain('channelNaming')
    }
    // Смена подписей не устаревает стадии: канонические имена не меняются
    useEdfParams.getState().markApplied()
    useEdfParams.getState().setParams({ channelNaming: '10-20' })
    expect(stageState('filter')).toBe('ready')
    expect(stageState('artifacts')).toBe('ready')
    expect(stageState('epochs')).toBe('ready')
    expect(useEdfParams.getState().params.channelNaming).toBe('10-20')
  })

  it('в localStorage уходят параметры, но не снимки результатов', () => {
    useEdfParams.getState().markApplied()
    useEdfParams.getState().setParams({ notchHz: 50 })

    const raw = localStorage.getItem('diplock.edf') ?? ''
    expect(raw).toContain('"notchHz":50')
    expect(raw).not.toContain('stageApplied')
  })
})

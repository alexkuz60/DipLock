/**
 * Кэш результатов открытой сессии в браузере (`sessionStorage`): «одна вкладка —
 * одна сессия» (правка 18.12.2026).
 *
 * Зачем: результаты расчётов живут в памяти вкладки (`shared/state/dipoleCalc`),
 * и перезагрузка страницы (F5, возврат по ссылке) их теряла — приходилось
 * пересчитывать. Источник истины — сервер (сохранённые результаты записи
 * подхватываются при открытии, `restoreFromDb`), а этот кэш — быстрый слой
 * поверх: возврат в ту же вкладку показывает результат мгновенно и без сети.
 *
 * `sessionStorage`, а не `localStorage`: кэш умирает вместе с вкладкой — данные
 * пациента не оседают на диске надолго (в результатах нет имени, только числа),
 * и «одна открытая сессия» = одна вкладка. Снимок помечен версией схемы: после
 * смены контракта старый снимок не читается (честное «пусто» → подхват из БД).
 */
import type {
  DipoleBatchResult,
  DipoleRefineResult,
  DipoleScanResult,
  EloretaResult,
  SpectrumResult,
} from '@/shared/api/types'

/** Версия схемы снимка: сменили состав полей — старые снимки не читаются. */
export const SESSION_CACHE_VERSION = 1

/** Префикс ключей в sessionStorage (ключ — recording_id). */
export const SESSION_CACHE_PREFIX = 'diplock.session.'

/** Снимок результатов одной записи: то, что показывается в разделе «Диполи». */
export type SessionSnapshot = {
  version: number
  recordingId: string
  savedAt: number
  result: DipoleScanResult | null
  batch: DipoleBatchResult | null
  activeBandKey: string | null
  playbackBandKeys: string[]
  spectrum: SpectrumResult | null
  refinedPoints: Record<number, DipoleRefineResult>
  eloretaResults: Record<number, EloretaResult>
}

/** Ключ снимка записи в sessionStorage. */
export function sessionKey(recordingId: string): string {
  return `${SESSION_CACHE_PREFIX}${recordingId}`
}

function storage(): Storage | null {
  try {
    // Приватный режим/политики браузера: кэш просто выключен, не ошибка
    return typeof sessionStorage === 'undefined' ? null : sessionStorage
  } catch {
    return null
  }
}

/**
 * Сохранить снимок. `false` — не сохранили (нет места/хранилище недоступно):
 * кэш сессии не обязателен, расчёт и показ результата от него не зависят.
 */
export function saveSession(snapshot: SessionSnapshot): boolean {
  const store = storage()
  if (!store) return false
  try {
    store.setItem(sessionKey(snapshot.recordingId), JSON.stringify(snapshot))
    return true
  } catch {
    return false // QuotaExceededError и прочее — молча: кэш не источник истины
  }
}

/** Прочитать снимок записи; `null` — снимка нет, он битый или чужой версии. */
export function loadSession(recordingId: string): SessionSnapshot | null {
  const store = storage()
  if (!store) return null
  let raw: string | null
  try {
    raw = store.getItem(sessionKey(recordingId))
  } catch {
    return null
  }
  if (!raw) return null
  try {
    const value = JSON.parse(raw) as Partial<SessionSnapshot> | null
    if (!value || value.version !== SESSION_CACHE_VERSION) return null
    if (value.recordingId !== recordingId) return null
    return {
      version: SESSION_CACHE_VERSION,
      recordingId,
      savedAt: Number(value.savedAt) || 0,
      result: (value.result ?? null) as DipoleScanResult | null,
      batch: (value.batch ?? null) as DipoleBatchResult | null,
      activeBandKey: typeof value.activeBandKey === 'string' ? value.activeBandKey : null,
      playbackBandKeys: Array.isArray(value.playbackBandKeys)
        ? value.playbackBandKeys.filter((key): key is string => typeof key === 'string')
        : [],
      spectrum: (value.spectrum ?? null) as SpectrumResult | null,
      refinedPoints: (value.refinedPoints ?? {}) as Record<number, DipoleRefineResult>,
      eloretaResults: (value.eloretaResults ?? {}) as Record<number, EloretaResult>,
    }
  } catch {
    return null
  }
}

/** Убрать снимок записи (например, при очистке кэша сессий). */
export function clearSession(recordingId: string): void {
  const store = storage()
  if (!store) return
  try {
    store.removeItem(sessionKey(recordingId))
  } catch {
    // хранилище недоступно — убирать нечего
  }
}

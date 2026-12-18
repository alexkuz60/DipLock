/**
 * Тесты кэша результатов открытой сессии в браузере (`shared/lib/sessionCache.ts`).
 *
 * Кэш — быстрый слой поверх сервера (sessionStorage): снимок живёт до закрытия
 * вкладки, помечен версией схемы и ключом записи; недоступное хранилище/нет
 * места — не ошибка (просто не сохранили).
 */
import { afterEach, describe, expect, it, vi } from 'vitest'
import {
  SESSION_CACHE_PREFIX,
  SESSION_CACHE_VERSION,
  clearSession,
  loadSession,
  saveSession,
  sessionKey,
  type SessionSnapshot,
} from './sessionCache'
import { dipoleScanResultFixture, spectrumResultFixture } from '@/test/fixtures'

function snapshot(recordingId: string, overrides: Partial<SessionSnapshot> = {}): SessionSnapshot {
  return {
    version: SESSION_CACHE_VERSION,
    recordingId,
    savedAt: 1_700_000_000_000,
    result: dipoleScanResultFixture(),
    batch: null,
    activeBandKey: null,
    playbackBandKeys: [],
    spectrum: null,
    refinedPoints: {},
    eloretaResults: {},
    ...overrides,
  }
}

describe('кэш сессии (sessionStorage)', () => {
  afterEach(() => {
    sessionStorage.clear()
    vi.restoreAllMocks()
  })

  it('сохраняет и читает снимок записи по её id', () => {
    expect(saveSession(snapshot('rec-1', { spectrum: spectrumResultFixture() }))).toBe(true)

    const loaded = loadSession('rec-1')
    expect(loaded?.recordingId).toBe('rec-1')
    expect(loaded?.result?.points).toHaveLength(4)
    expect(loaded?.spectrum?.bands).toHaveLength(13)
    expect(sessionKey('rec-1')).toBe(`${SESSION_CACHE_PREFIX}rec-1`)
    // Чужой записи снимка нет
    expect(loadSession('rec-2')).toBeNull()
  })

  it('не читает снимок чужой версии схемы и битый JSON — честное «пусто»', () => {
    sessionStorage.setItem(
      sessionKey('rec-1'),
      JSON.stringify(snapshot('rec-1', { version: SESSION_CACHE_VERSION + 1 })),
    )
    expect(loadSession('rec-1')).toBeNull()

    sessionStorage.setItem(sessionKey('rec-2'), '{не json')
    expect(loadSession('rec-2')).toBeNull()

    // Снимок с другим recordingId внутри — не наш
    sessionStorage.setItem(sessionKey('rec-3'), JSON.stringify(snapshot('rec-9')))
    expect(loadSession('rec-3')).toBeNull()
  })

  it('нет места в хранилище — сохранение возвращает false, а не бросает', () => {
    vi.spyOn(Storage.prototype, 'setItem').mockImplementation(() => {
      throw new Error('QuotaExceededError')
    })
    expect(saveSession(snapshot('rec-1'))).toBe(false)
  })

  it('clearSession убирает снимок записи', () => {
    saveSession(snapshot('rec-1'))
    clearSession('rec-1')
    expect(loadSession('rec-1')).toBeNull()
  })
})

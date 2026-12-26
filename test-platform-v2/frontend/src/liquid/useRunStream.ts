import { useEffect, useRef, useState } from 'react'
import { resolveApiUrl } from '@/api/baseUrl'
import { useAuthStore } from '@/stores/auth'
import type { UnifiedRunEvent } from './apiRuns'

export type StreamConnectionState = 'idle' | 'connecting' | 'live' | 'reconnecting' | 'closed' | 'error'

export const TERMINAL_EVENTS = new Set(['run_completed', 'run_failed', 'run_cancelled'])

const MAX_RETRIES = 4
const RETRY_DELAYS_MS = [1000, 2000, 4000, 4000]

export function parseSseChunk(buffer: string): { events: UnifiedRunEvent[]; remainder: string } {
  const normalized = buffer.replace(/\r\n/g, '\n')
  const blocks = normalized.split('\n\n')
  const remainder = blocks.pop() ?? ''
  const events: UnifiedRunEvent[] = []

  for (const rawBlock of blocks) {
    const trimmed = rawBlock.trim()
    if (!trimmed || trimmed.startsWith(':')) continue
    let id = 0
    let eventName = ''
    const dataLines: string[] = []
    for (const line of trimmed.split('\n')) {
      if (line.startsWith(':')) continue
      if (line.startsWith('id:')) {
        const parsedId = Number(line.slice(3).trim())
        if (Number.isFinite(parsedId)) id = parsedId
      } else if (line.startsWith('event:')) {
        eventName = line.slice(6).trim()
      } else if (line.startsWith('data:')) {
        dataLines.push(line.slice(5).trimStart())
      }
    }
    if (dataLines.length === 0) continue
    try {
      const parsed = JSON.parse(dataLines.join('\n')) as Partial<UnifiedRunEvent>
      if (parsed && typeof parsed === 'object') {
        events.push({
          seq: typeof parsed.seq === 'number' ? parsed.seq : id,
          run_id: String(parsed.run_id || ''),
          event_type: String(parsed.event_type || eventName || 'message'),
          timestamp: String(parsed.timestamp || new Date().toISOString()),
          step_index: typeof parsed.step_index === 'number' ? parsed.step_index : null,
          payload: parsed.payload && typeof parsed.payload === 'object' ? parsed.payload : {},
        })
      }
    } catch {
      /* ignore malformed SSE frame */
    }
  }
  return { events, remainder }
}

function mergeEvents(prev: UnifiedRunEvent[], incoming: UnifiedRunEvent[]): UnifiedRunEvent[] {
  if (incoming.length === 0) return prev
  const bySeq = new Map<number, UnifiedRunEvent>()
  for (const ev of prev) bySeq.set(ev.seq, ev)
  let changed = false
  for (const ev of incoming) {
    if (!bySeq.has(ev.seq)) {
      bySeq.set(ev.seq, ev)
      changed = true
    }
  }
  if (!changed) return prev
  return [...bySeq.values()].sort((a, b) => a.seq - b.seq)
}

export function useRunStream(
  runId: string,
  enabled: boolean,
  initialEvents?: UnifiedRunEvent[],
  onTerminal?: (event: UnifiedRunEvent) => void,
) {
  const [events, setEvents] = useState<UnifiedRunEvent[]>(initialEvents || [])
  const [connectionState, setConnectionState] = useState<StreamConnectionState>('idle')
  const onTerminalRef = useRef(onTerminal)
  onTerminalRef.current = onTerminal
  const lastSeqRef = useRef(0)

  useEffect(() => {
    if (initialEvents && initialEvents.length > 0) {
      setEvents((prev) => mergeEvents(prev, initialEvents))
      const maxSeq = initialEvents.reduce((m, e) => Math.max(m, e.seq), 0)
      lastSeqRef.current = Math.max(lastSeqRef.current, maxSeq)
    }
  }, [initialEvents])

  useEffect(() => {
    setEvents(initialEvents || [])
    lastSeqRef.current = (initialEvents || []).reduce((m, e) => Math.max(m, e.seq), 0)
  }, [runId])

  useEffect(() => {
    if (!runId || !enabled) {
      setConnectionState(runId ? 'closed' : 'idle')
      return
    }

    let cancelled = false
    let retryCount = 0
    let activeAbort: AbortController | null = null
    let timer: ReturnType<typeof setTimeout> | null = null

    const connect = async () => {
      if (cancelled) return
      setConnectionState(retryCount === 0 ? 'connecting' : 'reconnecting')
      activeAbort = new AbortController()
      const { token, currentProjectId } = useAuthStore.getState()
      const headers: Record<string, string> = { Accept: 'text/event-stream' }
      if (token) headers.Authorization = `Bearer ${token}`
      if (currentProjectId) headers['X-Project-Id'] = String(currentProjectId)
      if (lastSeqRef.current > 0) headers['Last-Event-ID'] = String(lastSeqRef.current)

      const url = `${resolveApiUrl(`qa-agent/v2/runs/${encodeURIComponent(runId)}/events`)}?last_event_id=${lastSeqRef.current}`

      try {
        const resp = await fetch(url, {
          method: 'GET',
          headers,
          credentials: 'include',
          signal: activeAbort.signal,
        })
        if (!resp.ok || !resp.body) {
          throw new Error(`SSE HTTP ${resp.status}`)
        }
        setConnectionState('live')
        retryCount = 0
        const reader = resp.body.getReader()
        const decoder = new TextDecoder('utf-8')
        let buffer = ''
        let sawTerminal = false

        while (!cancelled) {
          const { value, done } = await reader.read()
          if (done) break
          buffer += decoder.decode(value, { stream: true })
          const parsed = parseSseChunk(buffer)
          buffer = parsed.remainder
          if (parsed.events.length > 0) {
            for (const ev of parsed.events) {
              lastSeqRef.current = Math.max(lastSeqRef.current, ev.seq)
              if (TERMINAL_EVENTS.has(ev.event_type)) {
                sawTerminal = true
                onTerminalRef.current?.(ev)
              }
            }
            setEvents((prev) => mergeEvents(prev, parsed.events))
          }
          if (sawTerminal) break
        }

        if (sawTerminal || cancelled) {
          setConnectionState('closed')
          return
        }
        throw new Error('SSE closed before terminal event')
      } catch {
        if (cancelled) return
        if (retryCount >= MAX_RETRIES) {
          setConnectionState('error')
          return
        }
        const delay = RETRY_DELAYS_MS[retryCount] ?? 4000
        retryCount += 1
        setConnectionState('reconnecting')
        timer = setTimeout(() => {
          void connect()
        }, delay)
      }
    }

    void connect()

    return () => {
      cancelled = true
      if (timer) clearTimeout(timer)
      activeAbort?.abort()
    }
  }, [runId, enabled])

  return { events, connectionState }
}

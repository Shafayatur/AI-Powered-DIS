import { useEffect, useRef, useState } from 'react'
import { ApiError, getDocumentStatus } from '../api/client'
import type { DocumentStatus } from '../api/types'

const POLL_INTERVAL_MS = 2000
const TERMINAL_STATUSES = new Set(['processed', 'failed'])
const API_KEY_ERROR = 'The API key was rejected. Check VITE_API_KEY.'

type PollState = {
  documentId: string | null
  status: DocumentStatus | null
  error: string | null
}

export function useStatusPolling(
  documentId: string | null,
  options: {
    enabled?: boolean
    onFinished?: (status: DocumentStatus) => void
  } = {},
) {
  const { enabled = true, onFinished } = options
  const [pollState, setPollState] = useState<PollState>({
    documentId: null,
    status: null,
    error: null,
  })
  const onFinishedRef = useRef(onFinished)

  useEffect(() => {
    onFinishedRef.current = onFinished
  }, [onFinished])

  useEffect(() => {
    if (!documentId || !enabled) return

    let active = true
    let timeout: number | undefined

    const poll = async () => {
      try {
        const latest = await getDocumentStatus(documentId)
        if (!active) return
        setPollState({ documentId, status: latest, error: null })
        if (TERMINAL_STATUSES.has(latest.status)) {
          onFinishedRef.current?.(latest)
          return
        }
      } catch (caught: unknown) {
        if (!active) return
        if (caught instanceof ApiError) {
          if (caught.status === 404) {
            setPollState((current) => ({
              documentId,
              status: current.documentId === documentId ? current.status : null,
              error: 'Document status is unavailable.',
            }))
            return
          }
          if (caught.status === 401 || caught.status === 403) {
            setPollState((current) => ({
              documentId,
              status: current.documentId === documentId ? current.status : null,
              error: API_KEY_ERROR,
            }))
            return
          }
        }
        setPollState((current) => ({
          documentId,
          status: current.documentId === documentId ? current.status : null,
          error:
            caught instanceof Error
              ? `${caught.message} Retrying…`
              : 'Unable to refresh status. Retrying…',
        }))
      }

      if (active) {
        timeout = window.setTimeout(() => {
          void poll()
        }, POLL_INTERVAL_MS)
      }
    }

    timeout = window.setTimeout(() => {
      void poll()
    }, 0)

    return () => {
      active = false
      if (timeout !== undefined) window.clearTimeout(timeout)
    }
  }, [documentId, enabled])

  return {
    status:
      pollState.documentId === documentId ? pollState.status : null,
    error: pollState.documentId === documentId ? pollState.error : null,
  }
}

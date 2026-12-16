import { useEffect, useRef, useState } from 'react'
import { ApiError, getDocumentStatus } from '../api/client'
import type { DocumentStatus } from '../api/types'

const POLL_INTERVAL_MS = 2000
const TERMINAL_STATUSES = new Set(['processed', 'failed'])

export function useStatusPolling(
  documentId: string | null,
  options: {
    enabled?: boolean
    onFinished?: (status: DocumentStatus) => void
  } = {},
) {
  const { enabled = true, onFinished } = options
  const [status, setStatus] = useState<DocumentStatus | null>(null)
  const [error, setError] = useState<string | null>(null)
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
        setStatus(latest)
        setError(null)
        if (TERMINAL_STATUSES.has(latest.status)) {
          onFinishedRef.current?.(latest)
          return
        }
      } catch (caught: unknown) {
        if (!active) return
        if (caught instanceof ApiError && caught.status === 404) {
          setError('Document status is unavailable.')
          return
        }
        setError(
          caught instanceof Error
            ? `${caught.message} Retrying…`
            : 'Unable to refresh status. Retrying…',
        )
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

  return { status, error }
}

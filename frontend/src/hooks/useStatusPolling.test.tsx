import { afterEach, describe, expect, it, vi } from 'vitest'
import { act, cleanup, render, screen } from '@testing-library/react'
import '@testing-library/jest-dom/vitest'
import { useStatusPolling } from './useStatusPolling'

const api = vi.hoisted(() => ({
  getDocumentStatus: vi.fn(),
  ApiError: class extends Error {
    readonly status: number
    readonly code: string

    constructor(
      status: number,
      code: string,
      message: string,
    ) {
      super(message)
      this.status = status
      this.code = code
    }
  },
}))

vi.mock('../api/client', () => api)

afterEach(() => {
  cleanup()
  vi.clearAllMocks()
  vi.useRealTimers()
})

function StatusProbe({ documentId = 'doc-1' }: { documentId?: string | null }) {
  const { status, error } = useStatusPolling(documentId)
  return (
    <>
      <p data-testid="status">{status?.status ?? 'null'}</p>
      <p data-testid="error">{error ?? 'null'}</p>
    </>
  )
}

function statusResponse(status: string) {
  return {
    status,
    review_state: 'pending',
    progress_stage: null,
    progress_current: 1,
    progress_total: 1,
    error_code: null,
    error_message: null,
    attempts: 1,
    updated_at: '2025-01-01T00:00:00Z',
  }
}

describe('useStatusPolling', () => {
  it('stops polling when the document is processed', async () => {
    vi.useFakeTimers()
    api.getDocumentStatus.mockResolvedValue(statusResponse('processed'))
    render(<StatusProbe />)

    await act(async () => {
      await vi.advanceTimersByTimeAsync(0)
    })
    expect(screen.getByTestId('status')).toHaveTextContent('processed')
    await act(async () => {
      await vi.advanceTimersByTimeAsync(6000)
    })

    expect(api.getDocumentStatus).toHaveBeenCalledTimes(1)
  })

  it('stops after an unauthorized response and exposes the API key message', async () => {
    vi.useFakeTimers()
    api.getDocumentStatus.mockRejectedValue(
      new api.ApiError(401, 'UNAUTHORIZED', 'Unauthorized'),
    )
    render(<StatusProbe />)

    await act(async () => {
      await vi.advanceTimersByTimeAsync(0)
    })
    expect(screen.getByTestId('error')).toHaveTextContent(
      'The API key was rejected. Check VITE_API_KEY.',
    )
    await act(async () => {
      await vi.advanceTimersByTimeAsync(4000)
    })

    expect(api.getDocumentStatus).toHaveBeenCalledTimes(1)
  })

  it('retries a server error and stops after a successful processed response', async () => {
    vi.useFakeTimers()
    api.getDocumentStatus
      .mockRejectedValueOnce(
        new api.ApiError(503, 'SERVICE_UNAVAILABLE', 'Service unavailable.'),
      )
      .mockResolvedValueOnce(statusResponse('processed'))
    render(<StatusProbe />)

    await act(async () => {
      await vi.advanceTimersByTimeAsync(0)
    })
    expect(screen.getByTestId('error')).toHaveTextContent(
      'Service unavailable. Retrying…',
    )
    expect(api.getDocumentStatus).toHaveBeenCalledTimes(1)

    await act(async () => {
      await vi.advanceTimersByTimeAsync(2000)
    })
    expect(screen.getByTestId('status')).toHaveTextContent('processed')
    await act(async () => {
      await vi.advanceTimersByTimeAsync(4000)
    })
    expect(api.getDocumentStatus).toHaveBeenCalledTimes(2)
  })

  it('does not expose the previous document status while the new request is pending', async () => {
    vi.useFakeTimers()
    api.getDocumentStatus.mockImplementation((id: string) =>
      id === 'doc-1'
        ? Promise.resolve(statusResponse('processing'))
        : new Promise(() => {}),
    )
    const { rerender } = render(<StatusProbe documentId="doc-1" />)
    await act(async () => {
      await vi.advanceTimersByTimeAsync(0)
    })
    expect(screen.getByTestId('status')).toHaveTextContent('processing')

    rerender(<StatusProbe documentId="doc-2" />)
    expect(screen.getByTestId('status')).toHaveTextContent('null')
    expect(screen.getByTestId('error')).toHaveTextContent('null')
    await act(async () => {
      await vi.advanceTimersByTimeAsync(0)
    })
    expect(screen.getByTestId('status')).toHaveTextContent('null')
    expect(api.getDocumentStatus).toHaveBeenLastCalledWith('doc-2')
  })
})

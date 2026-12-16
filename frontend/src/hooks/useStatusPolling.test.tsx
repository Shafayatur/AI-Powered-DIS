import { afterEach, describe, expect, it, vi } from 'vitest'
import { act, cleanup, render, screen } from '@testing-library/react'
import '@testing-library/jest-dom/vitest'
import { useStatusPolling } from './useStatusPolling'

const getDocumentStatus = vi.hoisted(() => vi.fn())

vi.mock('../api/client', () => ({
  getDocumentStatus,
}))

afterEach(() => {
  cleanup()
  vi.clearAllMocks()
  vi.useRealTimers()
})

function StatusProbe() {
  const { status } = useStatusPolling('doc-1')
  return <p>{status?.status ?? 'waiting'}</p>
}

describe('useStatusPolling', () => {
  it('stops polling when the document is processed', async () => {
    vi.useFakeTimers()
    getDocumentStatus.mockResolvedValue({
      status: 'processed',
      review_state: 'pending',
      progress_stage: null,
      progress_current: 1,
      progress_total: 1,
      error_code: null,
      error_message: null,
      attempts: 1,
      updated_at: '2025-01-01T00:00:00Z',
    })
    render(<StatusProbe />)

    await act(async () => {
      await vi.advanceTimersByTimeAsync(0)
    })
    expect(screen.getByText('processed')).toBeInTheDocument()
    await act(async () => {
      await vi.advanceTimersByTimeAsync(6000)
    })

    expect(getDocumentStatus).toHaveBeenCalledTimes(1)
  })
})

import { afterEach, describe, expect, it, vi } from 'vitest'
import { act, cleanup, fireEvent, render, screen } from '@testing-library/react'
import '@testing-library/jest-dom/vitest'
import { MemoryRouter, Route, Routes, useNavigate } from 'react-router-dom'
import type { ReactNode } from 'react'
import { DocumentsPage } from './DocumentsPage'
import { UploadPage } from './UploadPage'
import { StatusBadge } from '../components/StatusBadge'

const api = vi.hoisted(() => ({
  uploadDocuments: vi.fn(),
  getDocumentStatus: vi.fn(),
  listDocuments: vi.fn(),
}))

vi.mock('../api/client', () => api)

afterEach(() => {
  cleanup()
  vi.clearAllMocks()
  vi.useRealTimers()
})

function renderPage(element: ReactNode, initialEntry: string) {
  return render(
    <MemoryRouter initialEntries={[initialEntry]}>{element}</MemoryRouter>,
  )
}

function NavigateWithoutSearch() {
  const navigate = useNavigate()
  return (
    <button onClick={() => navigate('/documents')} type="button">
      Navigate without search
    </button>
  )
}

describe('UploadPage', () => {
  it('shows accepted and rejected file results', async () => {
    api.uploadDocuments.mockResolvedValue({
      items: [
        {
          filename: 'invoice.pdf',
          id: 'doc-1',
          status: 'queued',
          error: null,
          same_content_as: ['prior-doc'],
        },
        {
          filename: 'broken.pdf',
          id: null,
          status: null,
          error: { code: 'CORRUPTED_FILE', message: 'The file is corrupted.' },
          same_content_as: [],
        },
      ],
    })
    api.getDocumentStatus.mockResolvedValue({
      status: 'processing',
      review_state: 'pending',
      progress_stage: 'Reading pages',
      progress_current: 1,
      progress_total: 3,
      error_code: null,
      error_message: null,
      attempts: 1,
      updated_at: '2025-01-01T00:00:00Z',
    })
    renderPage(<UploadPage />, '/upload')
    const fileInput = document.querySelector('input[type="file"]')
    if (!fileInput) throw new Error('File input was not rendered.')
    fireEvent.change(fileInput, {
      target: {
        files: [
          new File(['pdf'], 'invoice.pdf', { type: 'application/pdf' }),
          new File(['broken'], 'broken.pdf', { type: 'application/pdf' }),
        ],
      },
    })
    fireEvent.click(screen.getByRole('button', { name: 'Upload 2 files' }))

    expect(await screen.findByRole('link', { name: 'Open document' })).toHaveAttribute(
      'href',
      '/documents/doc-1',
    )
    expect(
      screen.getByText(/This content was uploaded before\./),
    ).toBeInTheDocument()
    expect(screen.getByRole('link', { name: 'View first match' })).toHaveAttribute(
      'href',
      '/documents/prior-doc',
    )
    expect(
      await screen.findByText('Rejected: The file is corrupted.'),
    ).toBeInTheDocument()
    expect(await screen.findByText('Reading pages (1/3)')).toBeInTheDocument()
    expect(
      screen.getByRole('link', { name: 'View all documents' }),
    ).toHaveAttribute('href', '/documents')
  })

  it('does not upload more than 20 files', () => {
    renderPage(<UploadPage />, '/upload')
    const fileInput = document.querySelector('input[type="file"]')
    if (!fileInput) throw new Error('File input was not rendered.')
    const files = Array.from({ length: 21 }, (_, index) =>
      new File(['pdf'], `invoice-${index}.pdf`, { type: 'application/pdf' }),
    )
    fireEvent.change(fileInput, { target: { files } })

    expect(
      screen.getByText('You can select a maximum of 20 files per upload.'),
    ).toBeInTheDocument()
    expect(api.uploadDocuments).not.toHaveBeenCalled()
  })

  it('ignores files added while an upload is in progress', async () => {
    let resolveUpload: ((response: { items: [] }) => void) | undefined
    api.uploadDocuments.mockImplementation(
      () =>
        new Promise((resolve) => {
          resolveUpload = resolve
        }),
    )
    renderPage(<UploadPage />, '/upload')
    const fileInput = document.querySelector('input[type="file"]')
    if (!fileInput) throw new Error('File input was not rendered.')
    fireEvent.change(fileInput, {
      target: { files: [new File(['first'], 'first.pdf')] },
    })
    expect(screen.getByRole('button', { name: 'Upload 1 file' })).toBeEnabled()
    fireEvent.click(screen.getByRole('button', { name: 'Upload 1 file' }))
    expect(screen.getByRole('button', { name: 'Uploading…' })).toBeDisabled()

    fireEvent.change(fileInput, {
      target: { files: [new File(['second'], 'second.pdf')] },
    })
    expect(screen.getByText('Selected files (1)')).toBeInTheDocument()
    expect(screen.queryByText('second.pdf')).not.toBeInTheDocument()

    await act(async () => {
      resolveUpload?.({ items: [] })
    })
  })
})

describe('DocumentsPage', () => {
  it('renders rows and passes URL filters to the API', async () => {
    api.listDocuments.mockResolvedValue({
      items: [
        {
          id: 'doc-2',
          original_filename: 'invoice-2.pdf',
          file_type: 'pdf',
          size_bytes: 100,
          status: 'processed',
          review_state: 'reviewed',
          error_code: null,
          error_message: null,
          page_count: 1,
          attempts: 1,
          created_at: '2025-12-01T00:00:00Z',
          processed_at: '2025-12-01T00:00:01Z',
          invoice: {
            invoice_number: 'INV-2',
            invoice_date: '2025-11-30',
            supplier_name: 'Acme Supplies',
            customer_name: null,
            total: '1234567890.12',
            currency: 'USD',
          },
          issue_counts: { error: 1, warning: 2, info: 0 },
        },
      ],
      total: 26,
      limit: 25,
      offset: 25,
    })
    renderPage(
      <DocumentsPage />,
      '/documents?q=Acme&status=processed&review_state=pending&date_from=2025-01-01&date_to=2025-12-31&sort=total&order=asc&page=2',
    )

    expect(await screen.findByText('Acme Supplies')).toBeInTheDocument()
    expect(screen.getByText('1234567890.12 USD')).toBeInTheDocument()
    expect(screen.getByText('1 error, 2 warnings')).toBeInTheDocument()
    expect(api.listDocuments).toHaveBeenCalledWith({
      q: 'Acme',
      status: 'processed',
      review_state: 'pending',
      date_from: '2025-01-01',
      date_to: '2025-12-31',
      sort: 'total',
      order: 'asc',
      limit: 25,
      offset: 25,
    })
  })

  it('shows the no-documents state and an upload link', async () => {
    api.listDocuments.mockResolvedValue({
      items: [],
      total: 0,
      limit: 25,
      offset: 0,
    })
    renderPage(<DocumentsPage />, '/documents')

    expect(
      await screen.findByText('No documents have been uploaded yet.'),
    ).toBeInTheDocument()
    expect(
      screen.getByRole('link', { name: 'Upload your first document' }),
    ).toHaveAttribute('href', '/upload')
  })

  it('resets the search field when the URL query is removed', async () => {
    vi.useFakeTimers()
    api.listDocuments.mockResolvedValue({
      items: [],
      total: 0,
      limit: 25,
      offset: 0,
    })
    render(
      <MemoryRouter initialEntries={['/documents']}>
        <Routes>
          <Route
            element={
              <>
                <NavigateWithoutSearch />
                <DocumentsPage />
              </>
            }
            path="/documents"
          />
        </Routes>
      </MemoryRouter>,
    )

    fireEvent.change(screen.getByRole('searchbox'), {
      target: { value: 'Acme' },
    })
    await act(async () => {
      await vi.advanceTimersByTimeAsync(300)
    })
    expect(api.listDocuments).toHaveBeenLastCalledWith(
      expect.objectContaining({ q: 'Acme' }),
    )

    fireEvent.click(screen.getByRole('button', { name: 'Navigate without search' }))
    expect(screen.getByRole('searchbox')).toHaveValue('')
  })

  it('shows page one when the requested page is empty but documents exist', async () => {
    api.listDocuments
      .mockResolvedValueOnce({
        items: [],
        total: 26,
        limit: 25,
        offset: 25,
      })
      .mockResolvedValueOnce({
        items: [
          {
            id: 'doc-1',
            original_filename: 'invoice.pdf',
            file_type: 'pdf',
            size_bytes: 100,
            status: 'processed',
            review_state: 'not_required',
            error_code: null,
            error_message: null,
            page_count: 1,
            attempts: 1,
            created_at: '2025-12-01T00:00:00Z',
            processed_at: '2025-12-01T00:00:01Z',
            invoice: null,
            issue_counts: { error: 0, warning: 0, info: 0 },
          },
        ],
        total: 26,
        limit: 25,
        offset: 0,
      })

    renderPage(<DocumentsPage />, '/documents?page=2')

    expect(await screen.findByText('invoice.pdf')).toBeInTheDocument()
    expect(api.listDocuments).toHaveBeenNthCalledWith(
      2,
      expect.objectContaining({ offset: 0 }),
    )
  })

  it('keeps the table when a completion refresh fails', async () => {
    api.listDocuments
      .mockResolvedValueOnce({
        items: [
          {
            id: 'doc-1',
            original_filename: 'invoice.pdf',
            file_type: 'pdf',
            size_bytes: 100,
            status: 'processing',
            review_state: 'pending',
            error_code: null,
            error_message: null,
            page_count: null,
            attempts: 1,
            created_at: '2025-12-01T00:00:00Z',
            processed_at: null,
            invoice: null,
            issue_counts: { error: 0, warning: 0, info: 0 },
          },
        ],
        total: 1,
        limit: 25,
        offset: 0,
      })
      .mockRejectedValueOnce(new Error('Refresh failed'))
    api.getDocumentStatus.mockResolvedValue({
      status: 'processed',
      review_state: 'pending',
      progress_stage: null,
      progress_current: 1,
      progress_total: 1,
      error_code: null,
      error_message: null,
      attempts: 1,
      updated_at: '2025-12-01T00:00:01Z',
    })
    renderPage(<DocumentsPage />, '/documents')

    expect(await screen.findByText('invoice.pdf')).toBeInTheDocument()
    expect(await screen.findByText('Refresh failed')).toBeInTheDocument()
    expect(screen.getByText('invoice.pdf')).toBeInTheDocument()
    expect(screen.queryByText('Refreshing documents…')).not.toBeInTheDocument()
  })
})

describe('StatusBadge', () => {
  it('uses clear review-state labels', () => {
    render(
      <>
        <StatusBadge kind="review" value="pending" />
        <StatusBadge kind="review" value="not_required" />
      </>,
    )

    expect(screen.getByText('Needs review')).toBeInTheDocument()
    expect(screen.getByText('Not required')).toBeInTheDocument()
  })
})

import { afterEach, describe, expect, it, vi } from 'vitest'
import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react'
import '@testing-library/jest-dom/vitest'
import {
  MemoryRouter,
  Route,
  Routes,
  useLocation,
  useNavigate,
} from 'react-router-dom'
import { SearchPage } from './SearchPage'
import type { SearchResponse } from '../api/types'

const api = vi.hoisted(() => ({
  ApiError: class extends Error {
    readonly status: number
    readonly code: string

    constructor(status: number, code: string, message: string) {
      super(message)
      this.status = status
      this.code = code
    }
  },
  searchDocuments: vi.fn(),
}))

vi.mock('../api/client', () => api)

afterEach(() => {
  cleanup()
  vi.clearAllMocks()
})

function makeResponse(
  query = 'invoice',
  warnings: string[] = [],
  snippet: string | null = 'Invoice [[INV-42]] for [[USD 40.00]].',
): SearchResponse {
  return {
    query,
    mode: 'hybrid',
    warnings,
    items: [
      {
        document: {
          id: 'doc-1',
          original_filename: 'invoice.pdf',
          file_type: 'pdf',
          size_bytes: 120,
          status: 'processed',
          review_state: 'pending',
          error_code: null,
          error_message: null,
          page_count: 1,
          attempts: 1,
          created_at: '2025-12-01T00:00:00Z',
          processed_at: '2025-12-01T00:00:01Z',
          invoice: {
            invoice_number: 'INV-42',
            invoice_date: '2025-11-30',
            supplier_name: 'Acme Supplies',
            customer_name: null,
            total: '40.00',
            currency: 'USD',
          },
          issue_counts: { error: 0, warning: 0, info: 0 },
        },
        score: 0.04,
        matched_by: ['keyword', 'semantic'],
        keyword_score: 0.8,
        similarity: 0.87,
        snippet,
      },
    ],
  }
}

function renderPage(initialEntry: string) {
  return render(
    <MemoryRouter initialEntries={[initialEntry]}>
      <SearchPage />
    </MemoryRouter>,
  )
}

function BackButton() {
  const navigate = useNavigate()
  return (
    <button onClick={() => navigate(-1)} type="button">
      Go back
    </button>
  )
}

function CurrentSearchUrl() {
  const location = useLocation()
  return <output aria-label="Current URL search">{location.search}</output>
}

describe('SearchPage', () => {
  it('shows the initial prompt without making a search request', () => {
    renderPage('/search')

    expect(
      screen.getByText(
        'Enter a query and select Search to find matching documents.',
      ),
    ).toBeInTheDocument()
    expect(api.searchDocuments).not.toHaveBeenCalled()
  })

  it('submits a hybrid search with filters in the URL and to the API', async () => {
    api.searchDocuments.mockResolvedValue(makeResponse('chairs'))
    renderPage('/search')

    fireEvent.change(screen.getByLabelText('Query'), {
      target: { value: 'chairs' },
    })
    fireEvent.change(screen.getByLabelText('Status'), {
      target: { value: 'processed' },
    })
    fireEvent.change(screen.getByLabelText('Review state'), {
      target: { value: 'pending' },
    })
    fireEvent.change(screen.getByLabelText('Supplier'), {
      target: { value: 'Acme Supplies' },
    })
    fireEvent.change(screen.getByLabelText('Invoice number'), {
      target: { value: 'INV-42' },
    })
    fireEvent.change(screen.getByLabelText('Currency'), {
      target: { value: 'USD' },
    })
    fireEvent.change(screen.getByLabelText('Invoice date from'), {
      target: { value: '2025-01-01' },
    })
    fireEvent.change(screen.getByLabelText('Invoice date to'), {
      target: { value: '2025-12-31' },
    })
    fireEvent.change(screen.getByLabelText('Minimum total'), {
      target: { value: '10.25' },
    })
    fireEvent.change(screen.getByLabelText('Maximum total'), {
      target: { value: '90.50' },
    })
    fireEvent.change(screen.getByLabelText('Issue code'), {
      target: { value: 'TOTAL_MISMATCH' },
    })
    fireEvent.click(screen.getByRole('button', { name: 'Search' }))

    expect(await screen.findByText('1 result')).toBeInTheDocument()
    expect(api.searchDocuments).toHaveBeenCalledWith({
      q: 'chairs',
      mode: 'hybrid',
      status: 'processed',
      review_state: 'pending',
      supplier: 'Acme Supplies',
      invoice_number: 'INV-42',
      currency: 'USD',
      date_from: '2025-01-01',
      date_to: '2025-12-31',
      min_total: '10.25',
      max_total: '90.50',
      issue_code: 'TOTAL_MISMATCH',
    })
  })

  it('safely highlights snippet markers and shows match metadata', async () => {
    api.searchDocuments.mockResolvedValue(
      makeResponse(
        'invoice',
        [],
        'Text [[<script>alert(1)</script>]] and [[INV-42]].',
      ),
    )
    const { container } = renderPage('/search?q=invoice&mode=hybrid')

    expect(await screen.findByRole('link', { name: 'invoice.pdf' })).toHaveAttribute(
      'href',
      '/documents/doc-1',
    )
    expect(container.querySelectorAll('mark')).toHaveLength(2)
    expect(container.querySelector('script')).not.toBeInTheDocument()
    expect(container.querySelector('mark')).toHaveTextContent(
      '<script>alert(1)</script>',
    )
    expect(screen.getByText('Matched by:')).toBeInTheDocument()
    expect(screen.getByText('Keyword, Semantic')).toBeInTheDocument()
    expect(screen.getByText('Similarity:')).toBeInTheDocument()
    expect(screen.getByText('0.87')).toBeInTheDocument()
  })

  it('renders warnings returned with search results', async () => {
    api.searchDocuments.mockResolvedValue(
      makeResponse('invoice', [
        'Semantic search is unavailable; showing keyword results only.',
      ]),
    )
    renderPage('/search?q=invoice&mode=hybrid')

    expect(
      await screen.findByRole('status', { name: 'Search warnings' }),
    ).toHaveTextContent(
      'Semantic search is unavailable; showing keyword results only.',
    )
  })

  it('shows an alert when semantic search is unavailable', async () => {
    api.searchDocuments.mockRejectedValue(
      new api.ApiError(
        503,
        'SEARCH_UNAVAILABLE',
        'Semantic search is not available.',
      ),
    )
    renderPage('/search?q=invoice&mode=semantic')

    expect(await screen.findByRole('alert')).toHaveTextContent(
      'Search unavailable',
    )
    expect(screen.getByRole('alert')).toHaveTextContent(
      'Semantic search is not available.',
    )
  })

  it('restores query and filters on back navigation', async () => {
    api.searchDocuments.mockResolvedValue(makeResponse())
    render(
      <MemoryRouter
        initialEntries={[
          '/search?q=before&mode=keyword&status=failed',
          '/search?q=after&mode=semantic&status=processed',
        ]}
        initialIndex={1}
      >
        <Routes>
          <Route
            element={
              <>
                <BackButton />
                <CurrentSearchUrl />
                <SearchPage />
              </>
            }
            path="/search"
          />
        </Routes>
      </MemoryRouter>,
    )

    expect(await screen.findByLabelText('Query')).toHaveValue('after')
    fireEvent.click(screen.getByRole('button', { name: 'Go back' }))

    await waitFor(() => {
      expect(screen.getByLabelText('Query')).toHaveValue('before')
      expect(screen.getByLabelText('Search mode')).toHaveValue('keyword')
      expect(screen.getByLabelText('Status')).toHaveValue('failed')
    })
    expect(screen.getByLabelText('Current URL search')).toHaveTextContent(
      'q=before',
    )
    await waitFor(() => {
      expect(api.searchDocuments).toHaveBeenLastCalledWith({
        q: 'before',
        mode: 'keyword',
        status: 'failed',
      })
    })
  })
})

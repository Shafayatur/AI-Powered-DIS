import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import {
  cleanup,
  fireEvent,
  render,
  screen,
  waitFor,
} from '@testing-library/react'
import '@testing-library/jest-dom/vitest'
import { MemoryRouter, Route, Routes, useNavigate } from 'react-router-dom'
import { DocumentDetailPage } from './DocumentDetailPage'
import type { DocumentDetail } from '../api/types'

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
  correctDocumentFields: vi.fn(),
  getDocument: vi.fn(),
  getDocumentEvents: vi.fn(),
  getDocumentFile: vi.fn(),
  getDocumentStatus: vi.fn(),
  getDocumentText: vi.fn(),
  getExtractions: vi.fn(),
  reprocessDocument: vi.fn(),
  reviewDocument: vi.fn(),
}))

vi.mock('../api/client', () => api)

let nextObjectUrl = 0
const createObjectUrl = vi.fn((_blob: Blob) => `blob:detail-${++nextObjectUrl}`)
const revokeObjectUrl = vi.fn((_url: string) => {})
let createObjectUrlDescriptor: PropertyDescriptor | undefined
let revokeObjectUrlDescriptor: PropertyDescriptor | undefined

beforeEach(() => {
  nextObjectUrl = 0
  createObjectUrl.mockClear()
  revokeObjectUrl.mockClear()
  createObjectUrlDescriptor = Object.getOwnPropertyDescriptor(
    URL,
    'createObjectURL',
  )
  revokeObjectUrlDescriptor = Object.getOwnPropertyDescriptor(
    URL,
    'revokeObjectURL',
  )
  Object.defineProperty(URL, 'createObjectURL', {
    configurable: true,
    value: createObjectUrl,
  })
  Object.defineProperty(URL, 'revokeObjectURL', {
    configurable: true,
    value: revokeObjectUrl,
  })

  api.getDocument.mockImplementation((id: string) =>
    Promise.resolve(makeDocument(id)),
  )
  api.getDocumentFile.mockResolvedValue(
    new Blob(['document contents'], { type: 'application/pdf' }),
  )
  api.getDocumentEvents.mockResolvedValue([])
  api.getDocumentText.mockResolvedValue([])
  api.getExtractions.mockResolvedValue([])
})

afterEach(() => {
  cleanup()
  vi.clearAllMocks()
  if (createObjectUrlDescriptor) {
    Object.defineProperty(URL, 'createObjectURL', createObjectUrlDescriptor)
  } else {
    Reflect.deleteProperty(URL, 'createObjectURL')
  }
  if (revokeObjectUrlDescriptor) {
    Object.defineProperty(URL, 'revokeObjectURL', revokeObjectUrlDescriptor)
  } else {
    Reflect.deleteProperty(URL, 'revokeObjectURL')
  }
})

function makeDocument(
  id = 'doc-1',
  overrides: Partial<DocumentDetail> = {},
): DocumentDetail {
  return {
    id,
    original_filename: `${id}.pdf`,
    file_type: 'pdf',
    size_bytes: 256,
    status: 'processed',
    review_state: 'pending',
    error_code: null,
    error_message: null,
    page_count: 1,
    attempts: 1,
    created_at: '2025-01-01T00:00:00Z',
    processed_at: '2025-01-01T00:00:01Z',
    invoice: {
      invoice_number: 'INV-100',
      invoice_date: '2025-01-01',
      supplier_name: 'Acme Supplies',
      customer_name: 'Example Buyer',
      total: '110.10',
      currency: 'USD',
    },
    issue_counts: { error: 1, warning: 1, info: 0 },
    progress_stage: null,
    progress_current: 1,
    progress_total: 1,
    extraction: {
      id: 'extraction-1',
      version: 3,
      source: 'llm',
      is_current: true,
      created_at: '2025-01-01T00:00:01Z',
      model_name: 'test-model',
      prompt_version: 'test-prompt',
      llm_calls: 1,
      input_tokens: 10,
      output_tokens: 10,
      result: {
        invoice_number: 'INV-100',
        invoice_date: '2025-01-01',
        supplier_name: 'Acme Supplies',
        customer_name: 'Example Buyer',
        subtotal: '100.10',
        tax: '10.00',
        total: '110.10',
        currency: 'USD',
        line_items: [
          {
            description: 'Widget',
            quantity: '2',
            unit_price: '50.05',
            amount: '100.10',
            raw: {},
          },
        ],
        field_meta: {
          invoice_number: {
            raw: 'INV-100',
            certainty: 'high',
            evidence: 'Invoice INV-100',
            grounded: true,
            issues: [],
          },
          total: {
            raw: '110.10',
            certainty: 'medium',
            evidence: null,
            grounded: false,
            issues: ['total_mismatch'],
          },
        },
        warnings: [],
        model_name: 'test-model',
        prompt_version: 'test-prompt',
      },
    },
    issues: [
      {
        id: 'issue-1',
        code: 'TOTAL_MISMATCH',
        severity: 'error',
        field: 'total',
        message: 'The extracted total does not match the line items.',
        details: {},
        created_at: '2025-01-01T00:00:01Z',
      },
      {
        id: 'issue-2',
        code: 'LOW_CONFIDENCE',
        severity: 'warning',
        field: 'supplier_name',
        message: 'Supplier name needs review.',
        details: {},
        created_at: '2025-01-01T00:00:01Z',
      },
    ],
    ...overrides,
  }
}

function NextDocumentButton() {
  const navigate = useNavigate()
  return (
    <button onClick={() => navigate('/documents/doc-2')} type="button">
      Next document
    </button>
  )
}

function renderDocument(id = 'doc-1') {
  return render(
    <MemoryRouter initialEntries={[`/documents/${id}`]}>
      <Routes>
        <Route
          element={
            <>
              <NextDocumentButton />
              <DocumentDetailPage />
            </>
          }
          path="/documents/:id"
        />
      </Routes>
    </MemoryRouter>,
  )
}

describe('DocumentDetailPage', () => {
  it('renders extracted values, certainty and grounding badges, and grouped issues', async () => {
    renderDocument()

    expect(
      await screen.findByRole('heading', { name: 'doc-1.pdf' }),
    ).toBeInTheDocument()
    expect(screen.getByText('Acme Supplies')).toBeInTheDocument()
    expect(screen.getByText('110.10')).toBeInTheDocument()
    expect(screen.getByText('High certainty')).toBeInTheDocument()
    expect(screen.getByText('Grounded')).toBeInTheDocument()
    expect(screen.getByText('Raw: INV-100')).toBeInTheDocument()
    expect(screen.getByText('Evidence: Invoice INV-100')).toBeInTheDocument()
    expect(screen.getByText('Medium certainty')).toBeInTheDocument()
    expect(screen.getByText('Not grounded')).toBeInTheDocument()
    expect(screen.getByRole('heading', { name: 'Errors' })).toBeInTheDocument()
    expect(screen.getByRole('heading', { name: 'Warnings' })).toBeInTheDocument()
  })

  it('creates a preview URL and revokes URLs on route change and unmount', async () => {
    api.getDocument.mockImplementation((id: string) =>
      Promise.resolve(makeDocument(id)),
    )
    const { unmount } = renderDocument()

    expect(await screen.findByTitle('Preview of doc-1.pdf')).toBeInTheDocument()
    expect(createObjectUrl).toHaveBeenCalledTimes(1)
    fireEvent.click(screen.getByRole('button', { name: 'Next document' }))

    expect(await screen.findByRole('heading', { name: 'doc-2.pdf' })).toBeInTheDocument()
    await waitFor(() => {
      expect(revokeObjectUrl).toHaveBeenCalledWith('blob:detail-1')
    })
    expect(createObjectUrl).toHaveBeenCalledTimes(2)

    unmount()
    expect(revokeObjectUrl).toHaveBeenCalledWith('blob:detail-2')
  })

  it('sends the extraction version and decimal correction values as strings', async () => {
    api.correctDocumentFields.mockResolvedValue(
      makeDocument('doc-1', {
        extraction: {
          ...makeDocument().extraction!,
          version: 4,
        },
      }),
    )
    renderDocument()
    await screen.findByRole('heading', { name: 'doc-1.pdf' })

    fireEvent.change(screen.getByLabelText('Total'), {
      target: { value: '999999999999999999.99' },
    })
    fireEvent.change(screen.getByLabelText('Correction note'), {
      target: { value: 'Verified against original' },
    })
    fireEvent.click(
      screen.getByRole('checkbox', {
        name: 'Mark reviewed after correction',
      }),
    )
    fireEvent.click(screen.getByRole('button', { name: 'Save corrections' }))

    await waitFor(() => {
      expect(api.correctDocumentFields).toHaveBeenCalledWith('doc-1', {
        expected_version: 3,
        fields: { total: '999999999999999999.99' },
        note: 'Verified against original',
        mark_reviewed: false,
      })
    })
  })

  it('shows a failed-document banner with the fallback message', async () => {
    api.getDocument.mockResolvedValue(
      makeDocument('doc-1', {
        status: 'failed',
        error_code: null,
        error_message: '  ',
      }),
    )
    renderDocument()

    expect(await screen.findByText('FAILED')).toBeInTheDocument()
    expect(
      screen.getByText(
        'Processing failed without a detailed error message.',
      ),
    ).toBeInTheDocument()
  })

  it.each([
    {
      status: 409,
      code: 'VERSION_CONFLICT',
      message: 'The current extraction version is 4.',
    },
    {
      status: 422,
      code: 'NO_CHANGES',
      message: 'The correction contains no changes.',
    },
  ])('shows the $status $code correction error', async ({
    status,
    code,
    message,
  }) => {
    api.correctDocumentFields.mockRejectedValue(
      new api.ApiError(status, code, message),
    )
    renderDocument()
    await screen.findByRole('heading', { name: 'doc-1.pdf' })
    fireEvent.click(screen.getByRole('button', { name: 'Save corrections' }))

    expect(await screen.findByRole('alert')).toHaveTextContent(message)
    if (code === 'VERSION_CONFLICT') {
      fireEvent.click(screen.getByRole('button', { name: 'Reload document' }))
      await waitFor(() => {
        expect(api.getDocument).toHaveBeenCalledTimes(2)
      })
    }
  })

  it('marks reviewed and requests reprocessing', async () => {
    api.reviewDocument.mockResolvedValue(
      makeDocument('doc-1', { review_state: 'reviewed' }),
    )
    api.reprocessDocument.mockResolvedValue({
      document_id: 'doc-1',
      job_id: 'job-1',
      status: 'queued',
    })
    renderDocument()
    await screen.findByRole('heading', { name: 'doc-1.pdf' })

    fireEvent.click(screen.getByRole('button', { name: 'Mark reviewed' }))
    expect(await screen.findByText('Document marked as reviewed.')).toBeInTheDocument()
    expect(api.reviewDocument).toHaveBeenCalledWith('doc-1')

    fireEvent.click(screen.getByRole('button', { name: 'Reprocess' }))
    expect(await screen.findByText('Reprocessing requested.')).toBeInTheDocument()
    expect(api.reprocessDocument).toHaveBeenCalledWith('doc-1', true)
  })

  it('loads extracted text only when its tab is selected', async () => {
    api.getDocumentText.mockResolvedValue([
      {
        page_number: 1,
        source: 'native',
        ocr_confidence: null,
        warnings: [],
        text: 'Extracted page text',
      },
    ])
    renderDocument()
    await screen.findByRole('heading', { name: 'doc-1.pdf' })
    expect(api.getDocumentText).not.toHaveBeenCalled()

    fireEvent.click(screen.getByRole('tab', { name: 'Extracted Text' }))
    expect(await screen.findByText('Extracted page text')).toBeInTheDocument()
    expect(api.getDocumentText).toHaveBeenCalledWith('doc-1')
  })

  it.each(['csv', 'xlsx'])(
    'does not fetch an automatic preview for .%s files, but downloads on demand',
    async (extension) => {
      const id = `report.${extension}`
      api.getDocument.mockResolvedValue(
        makeDocument(id, {
          original_filename: id,
          file_type: extension,
        }),
      )
      const anchorClick = vi
        .spyOn(HTMLAnchorElement.prototype, 'click')
        .mockImplementation(() => {})
      renderDocument(id)
      await screen.findByRole('heading', { name: id })

      expect(api.getDocumentFile).not.toHaveBeenCalled()
      fireEvent.click(screen.getByRole('button', { name: 'Download' }))

      await waitFor(() => {
        expect(api.getDocumentFile).toHaveBeenCalledWith(id)
      })
      expect(anchorClick).toHaveBeenCalledOnce()
    },
  )
})

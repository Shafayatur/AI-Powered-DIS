import { useCallback, useEffect, useRef, useState } from 'react'
import { Link, useParams } from 'react-router-dom'
import {
  ApiError,
  correctDocumentFields,
  getDocument,
  getDocumentEvents,
  getDocumentFile,
  getDocumentText,
  getExtractions,
  reprocessDocument,
  reviewDocument,
} from '../api/client'
import type {
  CorrectionFields,
  CorrectionLineItem,
  CorrectDocumentFieldsRequest,
  DocumentDetail,
  EventOut,
  ExtractionLineItem,
  ExtractionVersionOut,
  FieldMeta,
  InvoiceExtraction,
  IssueOut,
  PageOut,
} from '../api/types'
import { StatusBadge } from '../components/StatusBadge'
import { EmptyState, ErrorState, Loading } from '../components/feedback'
import { useStatusPolling } from '../hooks/useStatusPolling'

type DetailTab = 'overview' | 'text' | 'events' | 'versions'

type DetailLoadState = {
  documentId: string
  request: number
  document: DocumentDetail | null
  error: string | null
}

type TabLoadState = {
  documentId: string
  tab: DetailTab
  request: number
  text?: PageOut[]
  events?: EventOut[]
  versions?: ExtractionVersionOut[]
  error: string | null
}

const TABS: { id: DetailTab; label: string }[] = [
  { id: 'overview', label: 'Overview' },
  { id: 'text', label: 'Extracted Text' },
  { id: 'events', label: 'Events' },
  { id: 'versions', label: 'Extraction Versions' },
]

const SCALAR_FIELDS = [
  { key: 'invoice_number', label: 'Invoice number' },
  { key: 'invoice_date', label: 'Invoice date' },
  { key: 'supplier_name', label: 'Supplier' },
  { key: 'customer_name', label: 'Customer' },
  { key: 'subtotal', label: 'Subtotal', decimal: true },
  { key: 'tax', label: 'Tax', decimal: true },
  { key: 'total', label: 'Total', decimal: true },
  { key: 'currency', label: 'Currency' },
] as const

type ScalarField = (typeof SCALAR_FIELDS)[number]['key']
type CorrectionFormFields = Record<ScalarField, string>

const LINE_ITEM_FIELDS = [
  { key: 'description', label: 'Description' },
  { key: 'quantity', label: 'Quantity', decimal: true },
  { key: 'unit_price', label: 'Unit price', decimal: true },
  { key: 'amount', label: 'Amount', decimal: true },
] as const

type LineItemField = (typeof LINE_ITEM_FIELDS)[number]['key']

function messageFromError(error: unknown): string {
  return error instanceof Error ? error.message : 'The request failed.'
}

function nullable(value: string): string | null {
  return value === '' ? null : value
}

function initialFormFields(
  extraction: InvoiceExtraction | null,
): CorrectionFormFields {
  return {
    invoice_number: extraction?.invoice_number ?? '',
    invoice_date: extraction?.invoice_date ?? '',
    supplier_name: extraction?.supplier_name ?? '',
    customer_name: extraction?.customer_name ?? '',
    subtotal: extraction?.subtotal ?? '',
    tax: extraction?.tax ?? '',
    total: extraction?.total ?? '',
    currency: extraction?.currency ?? '',
  }
}

function updateDocumentState(
  current: DetailLoadState | null,
  documentId: string,
  document: DocumentDetail,
): DetailLoadState | null {
  if (!current || current.documentId !== documentId) return current
  return { ...current, document, error: null }
}

function ExtractionValue({
  label,
  value,
  meta,
}: {
  label: string
  value: string | null | undefined
  meta?: FieldMeta
}) {
  return (
    <div className="rounded-control border border-line bg-surface p-4">
      <dt className="text-xs font-medium uppercase tracking-wide text-muted">
        {label}
      </dt>
      <dd className="mt-1 break-words font-medium text-ink">{value || '—'}</dd>
      {meta && (
        <div className="mt-2 space-y-2">
          {(meta.raw !== null || meta.evidence !== null) && (
            <div className="space-y-1 break-words text-xs text-muted">
              {meta.raw !== null && <p>Raw: {meta.raw}</p>}
              {meta.evidence !== null && <p>Evidence: {meta.evidence}</p>}
            </div>
          )}
          <div className="flex flex-wrap gap-2">
            {meta.certainty && (
              <span className="rounded-pill bg-soft px-2 py-1 text-xs text-muted">
                {meta.certainty[0]?.toUpperCase()}
                {meta.certainty.slice(1)} certainty
              </span>
            )}
            {meta.grounded !== null && (
              <span
                className={`rounded-pill px-2 py-1 text-xs ${
                  meta.grounded
                    ? 'bg-success/10 text-success'
                    : 'bg-warning/10 text-warning'
                }`}
              >
                {meta.grounded ? 'Grounded' : 'Not grounded'}
              </span>
            )}
          </div>
        </div>
      )}
    </div>
  )
}

function ExtractedFields({ extraction }: { extraction: InvoiceExtraction | null }) {
  if (!extraction) {
    return <EmptyState description="No extracted fields are available." />
  }

  const values: Record<ScalarField, string | null> = {
    invoice_number: extraction.invoice_number,
    invoice_date: extraction.invoice_date,
    supplier_name: extraction.supplier_name,
    customer_name: extraction.customer_name,
    subtotal: extraction.subtotal,
    tax: extraction.tax,
    total: extraction.total,
    currency: extraction.currency,
  }

  return (
    <div className="space-y-6">
      <dl className="grid gap-3 sm:grid-cols-2 lg:grid-cols-4">
        {SCALAR_FIELDS.map(({ key, label }) => (
          <ExtractionValue
            key={key}
            label={label}
            meta={extraction.field_meta[key]}
            value={values[key]}
          />
        ))}
      </dl>
      <section className="space-y-3">
        <h3 className="text-lg font-semibold text-ink">Line items</h3>
        {extraction.line_items.length === 0 ? (
          <EmptyState description="No line items were extracted." />
        ) : (
          <div className="overflow-x-auto rounded-card border border-line bg-surface">
            <table className="min-w-[640px] w-full text-left text-sm">
              <thead className="bg-soft text-muted">
                <tr>
                  {LINE_ITEM_FIELDS.map((field) => (
                    <th className="px-4 py-3" key={field.key} scope="col">
                      {field.label}
                    </th>
                  ))}
                </tr>
              </thead>
              <tbody className="divide-y divide-line">
                {extraction.line_items.map((item, index) => (
                  <tr key={index}>
                    <td className="px-4 py-3">{item.description ?? '—'}</td>
                    <td className="px-4 py-3">{item.quantity ?? '—'}</td>
                    <td className="px-4 py-3">{item.unit_price ?? '—'}</td>
                    <td className="px-4 py-3">{item.amount ?? '—'}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </section>
    </div>
  )
}

function Issues({ issues }: { issues: IssueOut[] }) {
  const grouped = issues.reduce<Record<string, IssueOut[]>>((groups, issue) => {
    groups[issue.severity] ??= []
    groups[issue.severity].push(issue)
    return groups
  }, {})
  const severityOrder = [
    'error',
    'warning',
    'info',
    ...Object.keys(grouped).filter(
      (severity) => !['error', 'warning', 'info'].includes(severity),
    ),
  ]
  const headings: Record<string, string> = {
    error: 'Errors',
    warning: 'Warnings',
    info: 'Information',
  }

  if (issues.length === 0) {
    return <EmptyState description="No validation issues." />
  }

  return (
    <div className="space-y-4">
      {severityOrder.map((severity) => {
        const items = grouped[severity]
        if (!items?.length) return null
        return (
          <section className="space-y-2" key={severity}>
            <h3 className="font-semibold capitalize text-ink">
              {headings[severity] ?? severity.replaceAll('_', ' ')}
            </h3>
            <ul className="space-y-2">
              {items.map((issue) => (
                <li
                  className="rounded-control border border-line bg-surface p-3"
                  key={issue.id}
                >
                  <p className="font-medium text-ink">{issue.message}</p>
                  <p className="mt-1 text-xs text-muted">
                    {issue.code}
                    {issue.field ? ` · ${issue.field}` : ''}
                  </p>
                </li>
              ))}
            </ul>
          </section>
        )
      })}
    </div>
  )
}

function CorrectionForm({
  documentId,
  extraction,
  onSaved,
  onReload,
}: {
  documentId: string
  extraction: NonNullable<DocumentDetail['extraction']>
  onSaved: (document: DocumentDetail) => void
  onReload: () => void
}) {
  const result = extraction.result
  const [values, setValues] = useState(() => initialFormFields(result))
  const [dirtyFields, setDirtyFields] = useState<Set<ScalarField>>(
    () => new Set(),
  )
  const [lineItems, setLineItems] = useState<ExtractionLineItem[]>(
    () => result?.line_items ?? [],
  )
  const [lineItemsTouched, setLineItemsTouched] = useState(false)
  const [pending, setPending] = useState(false)
  const [error, setError] = useState('')
  const [errorCode, setErrorCode] = useState<string | null>(null)
  const [note, setNote] = useState('')
  const [markReviewed, setMarkReviewed] = useState(true)

  function updateField(field: ScalarField, value: string) {
    setValues((current) => ({ ...current, [field]: value }))
    setDirtyFields((current) => new Set(current).add(field))
  }

  function updateLineItem(index: number, field: LineItemField, value: string) {
    setLineItems((current) =>
      current.map((item, itemIndex) =>
        itemIndex === index ? { ...item, [field]: value } : item,
      ),
    )
    setLineItemsTouched(true)
  }

  function createCorrection(): CorrectDocumentFieldsRequest {
    const fields: CorrectionFields = {}
    if (dirtyFields.has('invoice_number')) {
      fields.invoice_number = nullable(values.invoice_number)
    }
    if (dirtyFields.has('invoice_date')) {
      fields.invoice_date = nullable(values.invoice_date)
    }
    if (dirtyFields.has('supplier_name')) {
      fields.supplier_name = nullable(values.supplier_name)
    }
    if (dirtyFields.has('customer_name')) {
      fields.customer_name = nullable(values.customer_name)
    }
    if (dirtyFields.has('subtotal')) {
      fields.subtotal = nullable(values.subtotal)
    }
    if (dirtyFields.has('tax')) fields.tax = nullable(values.tax)
    if (dirtyFields.has('total')) fields.total = nullable(values.total)
    if (dirtyFields.has('currency')) {
      fields.currency = nullable(values.currency)
    }

    const correction: CorrectDocumentFieldsRequest = {
      expected_version: extraction.version,
      fields,
      note: nullable(note),
      mark_reviewed: markReviewed,
    }
    if (lineItemsTouched) {
      correction.line_items = lineItems.map((item): CorrectionLineItem => ({
        description: nullable(item.description ?? ''),
        quantity: nullable(item.quantity ?? ''),
        unit_price: nullable(item.unit_price ?? ''),
        amount: nullable(item.amount ?? ''),
      }))
    }
    return correction
  }

  async function submit(event: React.FormEvent<HTMLFormElement>) {
    event.preventDefault()
    setPending(true)
    setError('')
    setErrorCode(null)
    try {
      const updated = await correctDocumentFields(
        documentId,
        createCorrection(),
      )
      onSaved(updated)
    } catch (caught: unknown) {
      setError(messageFromError(caught))
      setErrorCode(caught instanceof ApiError ? caught.code : null)
    } finally {
      setPending(false)
    }
  }

  return (
    <section className="space-y-4 border-t border-line pt-6">
      <h3 className="text-lg font-semibold text-ink">Correct extracted fields</h3>
      <form className="space-y-5" onSubmit={(event) => void submit(event)}>
        <div className="grid gap-4 sm:grid-cols-2">
          {SCALAR_FIELDS.map((field) => (
            <label
              className="space-y-1 text-sm font-medium text-ink"
              key={field.key}
            >
              {field.label}
              <input
                className="w-full rounded-control border border-line bg-surface px-3 py-2 font-normal"
                inputMode={
                  'decimal' in field && field.decimal ? 'decimal' : undefined
                }
                onChange={(event) =>
                  updateField(field.key, event.target.value)
                }
                type={field.key === 'invoice_date' ? 'date' : 'text'}
                value={values[field.key]}
              />
            </label>
          ))}
        </div>

        <fieldset className="space-y-3">
          <legend className="font-semibold text-ink">Line items</legend>
          {lineItems.map((item, index) => (
            <div
              className="grid gap-3 rounded-control border border-line p-3 sm:grid-cols-2 lg:grid-cols-4"
              key={index}
            >
              {LINE_ITEM_FIELDS.map((field) => (
                <label
                  className="space-y-1 text-sm font-medium text-ink"
                  key={field.key}
                >
                  {field.label}
                  <input
                    className="w-full rounded-control border border-line bg-surface px-3 py-2 font-normal"
                    inputMode={
                      'decimal' in field && field.decimal
                        ? 'decimal'
                        : undefined
                    }
                    onChange={(event) =>
                      updateLineItem(index, field.key, event.target.value)
                    }
                    type="text"
                    value={item[field.key] ?? ''}
                  />
                </label>
              ))}
              <button
                className="text-left text-sm font-medium text-danger sm:col-span-2 lg:col-span-4"
                onClick={() => {
                  setLineItems((current) =>
                    current.filter((_, itemIndex) => itemIndex !== index),
                  )
                  setLineItemsTouched(true)
                }}
                type="button"
              >
                Remove line item
              </button>
            </div>
          ))}
          <button
            className="rounded-control border border-line bg-surface px-3 py-2 text-sm font-medium text-ink"
            onClick={() => {
              setLineItems((current) => [
                ...current,
                {
                  description: '',
                  quantity: null,
                  unit_price: null,
                  amount: null,
                  raw: {},
                },
              ])
              setLineItemsTouched(true)
            }}
            type="button"
          >
            Add line item
          </button>
        </fieldset>

        <label className="block space-y-1 text-sm font-medium text-ink">
          Correction note
          <textarea
            className="w-full rounded-control border border-line bg-surface px-3 py-2 font-normal"
            onChange={(event) => setNote(event.target.value)}
            rows={3}
            value={note}
          />
        </label>
        <label className="flex items-center gap-2 text-sm text-ink">
          <input
            checked={markReviewed}
            onChange={(event) => setMarkReviewed(event.target.checked)}
            type="checkbox"
          />
          Mark reviewed after correction
        </label>

        {error && (
          <div className="space-y-2">
            <p className="text-sm text-danger" role="alert">
              {error}
            </p>
            {errorCode === 'VERSION_CONFLICT' && (
              <button
                className="rounded-control border border-line bg-surface px-4 py-2 text-sm font-medium text-ink"
                onClick={onReload}
                type="button"
              >
                Reload document
              </button>
            )}
          </div>
        )}
        <button
          className="rounded-control bg-accent px-4 py-2 text-sm font-semibold text-accent-foreground disabled:opacity-50"
          disabled={pending}
          type="submit"
        >
          {pending ? 'Saving…' : 'Save corrections'}
        </button>
      </form>
    </section>
  )
}

function DocumentDetailContent({ documentId }: { documentId: string }) {
  const [detailRequest, setDetailRequest] = useState(0)
  const [detailState, setDetailState] = useState<DetailLoadState | null>(null)
  const [activeTab, setActiveTab] = useState<DetailTab>('overview')
  const [tabRequest, setTabRequest] = useState(0)
  const [tabState, setTabState] = useState<TabLoadState | null>(null)
  const [previewState, setPreviewState] = useState<{
    documentId: string
    url: string | null
    blob: Blob | null
    error: string | null
  } | null>(null)
  const [downloadError, setDownloadError] = useState('')
  const [downloadPending, setDownloadPending] = useState(false)
  const [actionPending, setActionPending] = useState(false)
  const [actionError, setActionError] = useState('')
  const [actionMessage, setActionMessage] = useState('')
  const previewUrlRef = useRef<string | null>(null)
  const previewRequestRef = useRef<Promise<Blob> | null>(null)
  const mountedRef = useRef(true)

  useEffect(() => {
    let active = true
    getDocument(documentId)
      .then((document) => {
        if (!active) return
        setDetailState({
          documentId,
          request: detailRequest,
          document,
          error: null,
        })
      })
      .catch((caught: unknown) => {
        if (!active) return
        setDetailState((current) => ({
          documentId,
          request: detailRequest,
          document:
            current?.documentId === documentId ? current.document : null,
          error: messageFromError(caught),
        }))
      })

    return () => {
      active = false
    }
  }, [documentId, detailRequest])

  const currentDetail =
    detailState?.documentId === documentId ? detailState : null
  const document = currentDetail?.document ?? null
  const detailLoading =
    !currentDetail || currentDetail.request !== detailRequest
  const detailError =
    currentDetail?.request === detailRequest ? currentDetail.error : null
  const currentPreview =
    previewState?.documentId === documentId ? previewState : null
  const currentTab =
    tabState?.documentId === documentId &&
    tabState.tab === activeTab &&
    tabState.request === tabRequest
      ? tabState
      : null

  useEffect(() => {
    if (activeTab === 'overview') return

    let active = true
    const base = {
      documentId,
      tab: activeTab,
      request: tabRequest,
      error: null,
    }
    const loadTab = async () => {
      try {
        if (activeTab === 'text') {
          const text = await getDocumentText(documentId)
          if (active) setTabState({ ...base, text })
        } else if (activeTab === 'events') {
          const events = await getDocumentEvents(documentId)
          if (active) setTabState({ ...base, events })
        } else {
          const versions = await getExtractions(documentId)
          if (active) setTabState({ ...base, versions })
        }
      } catch (caught: unknown) {
        if (active) setTabState({ ...base, error: messageFromError(caught) })
      }
    }
    void loadTab()

    return () => {
      active = false
    }
  }, [activeTab, documentId, tabRequest])

  const onStatusFinished = useCallback(
    (status: NonNullable<ReturnType<typeof useStatusPolling>['status']>) => {
      setDetailState((current) => {
        if (!current?.document || current.documentId !== documentId) {
          return current
        }
        return {
          ...current,
          document: {
            ...current.document,
            status: status.status,
            review_state: status.review_state,
            progress_stage: status.progress_stage,
            progress_current: status.progress_current,
            progress_total: status.progress_total,
          },
        }
      })
      setDetailRequest((current) => current + 1)
    },
    [documentId],
  )
  const { status: liveStatus, error: statusError } = useStatusPolling(
    documentId,
    {
      enabled:
        !!document &&
        !['processed', 'failed'].includes(document.status),
      onFinished: onStatusFinished,
    },
  )

  async function handleReview() {
    setActionPending(true)
    setActionError('')
    setActionMessage('')
    try {
      const updated = await reviewDocument(documentId)
      setDetailState((current) =>
        updateDocumentState(current, documentId, updated),
      )
      setActionMessage('Document marked as reviewed.')
    } catch (caught: unknown) {
      setActionError(messageFromError(caught))
    } finally {
      setActionPending(false)
    }
  }

  async function handleReprocess() {
    setActionPending(true)
    setActionError('')
    setActionMessage('')
    try {
      await reprocessDocument(documentId, true)
      setActionMessage('Reprocessing requested.')
      setDetailRequest((current) => current + 1)
    } catch (caught: unknown) {
      setActionError(messageFromError(caught))
    } finally {
      setActionPending(false)
    }
  }

  async function handleDownload() {
    if (!document) return
    setDownloadPending(true)
    setDownloadError('')
    try {
      const blob =
        currentPreview?.blob ??
        (await (previewRequestRef.current ?? getDocumentFile(documentId)))
      if (!mountedRef.current) return
      let url = previewUrlRef.current
      if (!url) {
        url = URL.createObjectURL(blob)
        previewUrlRef.current = url
        setPreviewState({ documentId, url, blob, error: null })
      }
      const anchor = window.document.createElement('a')
      anchor.href = url
      anchor.download = document.original_filename
      anchor.click()
    } catch (caught: unknown) {
      setDownloadError(messageFromError(caught))
    } finally {
      if (mountedRef.current) setDownloadPending(false)
    }
  }

  const extension =
    document?.original_filename.split('.').pop()?.toLowerCase() ?? ''
  const inlinePdf = extension === 'pdf'
  const inlineImage = ['png', 'jpg', 'jpeg'].includes(extension)
  const previewable = inlinePdf || inlineImage
  const previewFilename = document?.original_filename

  useEffect(() => {
    let active = true
    mountedRef.current = true

    const cleanup = () => {
      active = false
      mountedRef.current = false
      previewRequestRef.current = null
      if (previewUrlRef.current) {
        URL.revokeObjectURL(previewUrlRef.current)
        previewUrlRef.current = null
      }
    }

    if (!previewFilename || !previewable) return cleanup

    const request = getDocumentFile(documentId)
    previewRequestRef.current = request
    request
      .then((blob) => {
        const url = URL.createObjectURL(blob)
        if (!active) {
          URL.revokeObjectURL(url)
          return
        }
        previewUrlRef.current = url
        setPreviewState({ documentId, url, blob, error: null })
      })
      .catch((caught: unknown) => {
        if (!active) return
        if (previewRequestRef.current === request) {
          previewRequestRef.current = null
        }
        setPreviewState({
          documentId,
          url: null,
          blob: null,
          error: messageFromError(caught),
        })
      })

    return cleanup
  }, [documentId, previewFilename, previewable])

  if (detailLoading && !document) {
    return <Loading message="Loading document…" />
  }
  if (detailError && !document) {
    return (
      <div className="space-y-3">
        <ErrorState title="Could not load document" message={detailError} />
        <button
          className="rounded-control border border-line bg-surface px-4 py-2 text-sm font-medium text-ink"
          onClick={() => setDetailRequest((current) => current + 1)}
          type="button"
        >
          Retry
        </button>
      </div>
    )
  }
  if (!document) return null

  const extraction = document.extraction?.result ?? null
  const statusValue = liveStatus?.status ?? document.status
  const reviewValue = liveStatus?.review_state ?? document.review_state
  const busyStatus = ['queued', 'processing'].includes(statusValue)
  const progressStage =
    liveStatus?.progress_stage ?? document.progress_stage
  const progressCurrent =
    liveStatus?.progress_current ?? document.progress_current
  const progressTotal = liveStatus?.progress_total ?? document.progress_total
  const failureMessage =
    document.error_message?.trim() ||
    'Processing failed without a detailed error message.'

  return (
    <section className="space-y-6">
      {statusValue === 'failed' && (
        <ErrorState
          title={document.error_code ?? 'FAILED'}
          message={failureMessage}
        />
      )}
      {detailError && (
        <div className="space-y-3">
          <ErrorState title="Could not refresh document" message={detailError} />
          <button
            className="rounded-control border border-line bg-surface px-4 py-2 text-sm font-medium text-ink"
            onClick={() => setDetailRequest((current) => current + 1)}
            type="button"
          >
            Retry
          </button>
        </div>
      )}

      <header className="space-y-4">
        <Link
          className="text-sm font-medium text-accent underline underline-offset-2"
          to="/documents"
        >
          Back to documents
        </Link>
        <div className="flex flex-wrap items-start justify-between gap-4">
          <div className="space-y-2">
            <h1 className="break-all text-3xl font-semibold tracking-tight text-ink">
              {document.original_filename}
            </h1>
            <div className="flex flex-wrap gap-2">
              <StatusBadge kind="status" value={statusValue} />
              <StatusBadge kind="review" value={reviewValue} />
            </div>
            {progressStage && (
              <p className="text-sm text-muted" aria-live="polite">
                {progressStage}
                {progressTotal > 0
                  ? ` (${progressCurrent}/${progressTotal})`
                  : ''}
              </p>
            )}
            {statusError && (
              <p className="text-sm text-warning" role="status">
                {statusError}
              </p>
            )}
          </div>
          <div className="flex flex-wrap gap-2">
            <button
              className="rounded-control border border-line bg-surface px-4 py-2 text-sm font-medium text-ink disabled:opacity-50"
              disabled={
                actionPending ||
                statusValue !== 'processed' ||
                reviewValue === 'reviewed'
              }
              onClick={() => void handleReview()}
              type="button"
            >
              Mark reviewed
            </button>
            <button
              className="rounded-control bg-accent px-4 py-2 text-sm font-semibold text-accent-foreground disabled:opacity-50"
              disabled={actionPending || busyStatus}
              onClick={() => void handleReprocess()}
              type="button"
            >
              Reprocess
            </button>
          </div>
        </div>
        {actionError && (
          <p className="text-sm text-danger" role="alert">
            {actionError}
          </p>
        )}
        {actionMessage && (
          <p className="text-sm text-success" role="status">
            {actionMessage}
          </p>
        )}
      </header>

      <nav
        aria-label="Document details"
        className="flex flex-wrap gap-2 border-b border-line"
        role="tablist"
      >
        {TABS.map((tab) => (
          <button
            aria-selected={activeTab === tab.id}
            className={`border-b-2 px-3 py-2 text-sm font-medium ${
              activeTab === tab.id
                ? 'border-accent text-accent'
                : 'border-transparent text-muted hover:text-ink'
            }`}
            key={tab.id}
            onClick={() => setActiveTab(tab.id)}
            role="tab"
            type="button"
          >
            {tab.label}
          </button>
        ))}
      </nav>

      {activeTab === 'overview' && (
        <div className="space-y-8" role="tabpanel">
          <section className="space-y-3">
            <div className="flex flex-wrap items-center justify-between gap-3">
              <h2 className="text-xl font-semibold text-ink">Original file</h2>
              <button
                className="rounded-control border border-line bg-surface px-4 py-2 text-sm font-medium text-ink disabled:opacity-50"
                disabled={downloadPending}
                onClick={() => void handleDownload()}
                type="button"
              >
                {downloadPending ? 'Preparing download…' : 'Download'}
              </button>
            </div>
            {downloadError && (
              <p className="text-sm text-danger" role="alert">
                {downloadError}
              </p>
            )}
            {!previewable ? (
              <div className="rounded-card border border-line bg-surface p-6">
                <p className="text-sm text-muted">
                  Preview is unavailable for this file type. Download the file or
                  view the Extracted Text tab.
                </p>
                <button
                  className="mt-3 text-sm font-medium text-accent underline underline-offset-2"
                  onClick={() => setActiveTab('text')}
                  type="button"
                >
                  View extracted text
                </button>
              </div>
            ) : currentPreview?.error ? (
              <div className="rounded-card border border-line bg-surface p-6">
                <p className="text-sm text-muted">
                  Preview is unavailable. Download the file or view the Extracted
                  Text tab.
                </p>
                <button
                  className="mt-3 text-sm font-medium text-accent underline underline-offset-2"
                  onClick={() => setActiveTab('text')}
                  type="button"
                >
                  View extracted text
                </button>
              </div>
            ) : !currentPreview?.url ? (
              <Loading message="Loading original file…" />
            ) : inlinePdf ? (
              <iframe
                className="h-[70vh] min-h-96 w-full rounded-card border border-line bg-surface"
                src={currentPreview.url}
                title={`Preview of ${document.original_filename}`}
              />
            ) : (
              <img
                alt={`Preview of ${document.original_filename}`}
                className="max-h-[70vh] max-w-full rounded-card border border-line object-contain"
                src={currentPreview.url}
              />
            )}
          </section>

          <section className="space-y-3">
            <h2 className="text-xl font-semibold text-ink">Extracted fields</h2>
            <ExtractedFields extraction={extraction} />
          </section>

          <section className="space-y-3">
            <h2 className="text-xl font-semibold text-ink">Issues</h2>
            <Issues issues={document.issues} />
          </section>

          {document.status === 'processed' && document.extraction && (
            <CorrectionForm
              documentId={documentId}
              extraction={document.extraction}
              key={`${documentId}-${document.extraction.version}`}
              onReload={() => setDetailRequest((current) => current + 1)}
              onSaved={(updated) =>
                setDetailState((current) =>
                  updateDocumentState(current, documentId, updated),
                )
              }
            />
          )}
        </div>
      )}

      {activeTab !== 'overview' && (
        <section className="space-y-4" role="tabpanel">
          {currentTab?.error && (
            <div className="space-y-3">
              <ErrorState title="Could not load tab data" message={currentTab.error} />
              <button
                className="rounded-control border border-line bg-surface px-4 py-2 text-sm font-medium text-ink"
                onClick={() => setTabRequest((current) => current + 1)}
                type="button"
              >
                Retry
              </button>
            </div>
          )}
          {!currentTab && <Loading message={`Loading ${activeTab}…`} />}
          {activeTab === 'text' &&
            currentTab &&
            !currentTab.error &&
            (currentTab.text?.length ? (
              <div className="space-y-4">
                {currentTab.text.map((page) => (
                  <article
                    className="space-y-2 rounded-card border border-line bg-surface p-4"
                    key={page.page_number}
                  >
                    <h2 className="font-semibold text-ink">
                      Page {page.page_number}
                    </h2>
                    {page.warnings.length > 0 && (
                      <p className="text-sm text-warning">
                        {page.warnings.join(', ')}
                      </p>
                    )}
                    <pre className="whitespace-pre-wrap break-words font-sans text-sm text-ink">
                      {page.text || 'No text on this page.'}
                    </pre>
                  </article>
                ))}
              </div>
            ) : (
              <EmptyState description="No extracted text is available." />
            ))}
          {activeTab === 'events' &&
            currentTab &&
            !currentTab.error &&
            (currentTab.events?.length ? (
              <ul className="space-y-3">
                {currentTab.events.map((event) => (
                  <li
                    className="rounded-card border border-line bg-surface p-4"
                    key={event.id}
                  >
                    <p className="font-medium text-ink">
                      {event.message ?? event.event_type}
                    </p>
                    <p className="mt-1 text-xs text-muted">
                      {event.event_type} · {event.created_at}
                    </p>
                  </li>
                ))}
              </ul>
            ) : (
              <EmptyState description="No events are available." />
            ))}
          {activeTab === 'versions' &&
            currentTab &&
            !currentTab.error &&
            (currentTab.versions?.length ? (
              <ul className="space-y-3">
                {currentTab.versions.map((version) => (
                  <li
                    className="flex flex-wrap justify-between gap-3 rounded-card border border-line bg-surface p-4"
                    key={version.id}
                  >
                    <div>
                      <p className="font-medium text-ink">
                        Version {version.version}
                        {version.is_current ? ' · Current' : ''}
                      </p>
                      <p className="text-sm text-muted">
                        {version.source} · {version.created_at}
                      </p>
                    </div>
                    <p className="text-sm text-muted">
                      {version.model_name ?? 'Model unavailable'}
                    </p>
                  </li>
                ))}
              </ul>
            ) : (
              <EmptyState description="No extraction versions are available." />
            ))}
        </section>
      )}
    </section>
  )
}

export function DocumentDetailPage() {
  const { id } = useParams()
  if (!id) {
    return (
      <ErrorState
        title="Document not found"
        message="The document ID is missing."
      />
    )
  }
  return <DocumentDetailContent documentId={id} key={id} />
}

import { useCallback, useEffect, useMemo, useState } from 'react'
import { Link, useSearchParams } from 'react-router-dom'
import { listDocuments } from '../api/client'
import type { DocumentList, DocumentListParams, DocumentSummary } from '../api/types'
import { StatusBadge } from '../components/StatusBadge'
import { EmptyState, ErrorState, Loading } from '../components/feedback'
import { useStatusPolling } from '../hooks/useStatusPolling'

const PAGE_SIZE = 25
const SORT_OPTIONS: DocumentListParams['sort'][] = [
  'created_at',
  'invoice_date',
  'total',
  'supplier_name',
  'original_filename',
]
const TERMINAL_STATUSES = new Set(['processed', 'failed'])

function DebouncedSearchInput({
  value,
  onCommit,
}: {
  value: string
  onCommit: (value: string) => void
}) {
  const [draft, setDraft] = useState(value)
  const [previous, setPrevious] = useState(value)
  if (value !== previous) {
    setPrevious(value)
    setDraft(value)
  }

  useEffect(() => {
    if (draft === value) return
    const timeout = window.setTimeout(() => onCommit(draft), 300)
    return () => window.clearTimeout(timeout)
  }, [draft, onCommit, value])

  return (
    <input
      className="w-full rounded-control border border-line bg-surface px-3 py-2 font-normal"
      onChange={(event) => setDraft(event.target.value)}
      placeholder="Search documents"
      type="search"
      value={draft}
    />
  )
}

function toListParams(query: URLSearchParams): DocumentListParams {
  const page = Math.max(1, Number.parseInt(query.get('page') ?? '1', 10) || 1)
  const sortValue = query.get('sort')
  const sort = SORT_OPTIONS.includes(sortValue as DocumentListParams['sort'])
    ? (sortValue as DocumentListParams['sort'])
    : 'created_at'
  const order = query.get('order') === 'asc' ? 'asc' : 'desc'

  return {
    q: query.get('q') || undefined,
    status: query.get('status') || undefined,
    review_state: query.get('review_state') || undefined,
    date_from: query.get('date_from') || undefined,
    date_to: query.get('date_to') || undefined,
    sort,
    order,
    limit: PAGE_SIZE,
    offset: (page - 1) * PAGE_SIZE,
  }
}

function hasActiveFilters(params: DocumentListParams): boolean {
  return Boolean(
    params.q ||
      params.status ||
      params.review_state ||
      params.date_from ||
      params.date_to,
  )
}

function formatTotal(document: DocumentSummary): string {
  const total = document.invoice?.total
  if (total === null || total === undefined) return '—'
  const currency = document.invoice?.currency
  return currency ? `${total} ${currency}` : total
}

function formatIssueCounts(document: DocumentSummary): string {
  const { error, warning, info } = document.issue_counts
  const counts = [
    error > 0 && `${error} ${error === 1 ? 'error' : 'errors'}`,
    warning > 0 && `${warning} ${warning === 1 ? 'warning' : 'warnings'}`,
    info > 0 && `${info} ${info === 1 ? 'info issue' : 'info issues'}`,
  ].filter(Boolean)

  return counts.length > 0 ? counts.join(', ') : 'None'
}

function DocumentStatusCell({
  document,
  onFinished,
}: {
  document: DocumentSummary
  onFinished: () => void
}) {
  const unfinished = !TERMINAL_STATUSES.has(document.status)
  const { status, error } = useStatusPolling(document.id, {
    enabled: unfinished,
    onFinished: () => onFinished(),
  })
  const currentStatus = status?.status ?? document.status
  const progress =
    status && (status.progress_stage || status.progress_total > 0)
      ? `${status.progress_stage ?? 'Processing'}${
          status.progress_total > 0
            ? ` (${status.progress_current}/${status.progress_total})`
            : ''
        }`
      : null

  return (
    <div className="space-y-1">
      <StatusBadge kind="status" value={currentStatus} />
      {progress && <p className="text-xs text-muted">{progress}</p>}
      {error && <p className="max-w-48 text-xs text-warning">{error}</p>}
    </div>
  )
}

export function DocumentsPage() {
  const [searchParams, setSearchParams] = useSearchParams()
  const queryString = searchParams.toString()
  const params = useMemo(
    () => toListParams(new URLSearchParams(queryString)),
    [queryString],
  )
  const page = Math.floor((params.offset ?? 0) / PAGE_SIZE) + 1
  const queryUrlValue = params.q ?? ''
  const [data, setData] = useState<DocumentList | null>(null)
  const [error, setError] = useState('')
  const [retry, setRetry] = useState(0)
  const [finishedRefreshQuery, setFinishedRefreshQuery] = useState<string | null>(
    null,
  )
  const requestKey = `${queryString}:${retry}`
  const [completedRequestKey, setCompletedRequestKey] = useState<string | null>(
    null,
  )
  const loading = completedRequestKey !== requestKey
  const requestError = completedRequestKey === requestKey ? error : ''
  const completionRefresh = finishedRefreshQuery === queryString

  const commitQuery = useCallback(
    (query: string) => {
      setSearchParams((current) => {
        const next = new URLSearchParams(current)
        if (query) next.set('q', query)
        else next.delete('q')
        next.delete('page')
        return next
      }, { replace: true })
    },
    [setSearchParams],
  )

  useEffect(() => {
    let active = true
    listDocuments(params)
      .then((response) => {
        if (!active) return
        if (response.total > 0 && response.items.length === 0 && params.offset) {
          setSearchParams((current) => {
            const next = new URLSearchParams(current)
            next.delete('page')
            return next
          }, { replace: true })
          return
        }
        setData(response)
        setError('')
        setCompletedRequestKey(requestKey)
      })
      .catch((caught: unknown) => {
        if (!active) return
        setError(
          caught instanceof Error ? caught.message : 'Unable to load documents.',
        )
        setCompletedRequestKey(requestKey)
      })

    return () => {
      active = false
    }
  }, [params, requestKey, setSearchParams])

  const setFilter = useCallback(
    (key: string, value: string) => {
      setSearchParams((current) => {
        const next = new URLSearchParams(current)
        if (value) next.set(key, value)
        else next.delete(key)
        next.delete('page')
        return next
      })
    },
    [setSearchParams],
  )

  const updatePage = (nextPage: number) => {
    setSearchParams((current) => {
      const next = new URLSearchParams(current)
      if (nextPage > 1) next.set('page', String(nextPage))
      else next.delete('page')
      return next
    })
  }

  const handleFinished = useCallback(() => {
    setFinishedRefreshQuery(queryString)
    setRetry((current) => current + 1)
  }, [queryString])

  const clearFilters = () => {
    setSearchParams((current) => {
      const next = new URLSearchParams(current)
      for (const key of [
        'q',
        'status',
        'review_state',
        'date_from',
        'date_to',
        'page',
      ]) {
        next.delete(key)
      }
      return next
    })
  }

  const filterValues = new URLSearchParams(queryString)
  const noMatches = hasActiveFilters(params)
  const totalPages = Math.max(1, Math.ceil((data?.total ?? 0) / PAGE_SIZE))

  return (
    <section className="space-y-6">
      <div className="flex flex-wrap items-end justify-between gap-4">
        <div>
          <h1 className="mt-2 text-3xl font-semibold tracking-tight text-ink">
            Documents
          </h1>
        </div>
        <Link
          className="rounded-control bg-accent px-4 py-2 text-sm font-semibold text-accent-foreground"
          to="/upload"
        >
          Upload documents
        </Link>
      </div>

      <section
        aria-label="Document filters"
        className="grid gap-4 rounded-card border border-line bg-surface p-4 sm:grid-cols-2 lg:grid-cols-4"
      >
        <label className="space-y-1 text-sm font-medium text-ink">
          Search
          <DebouncedSearchInput
            onCommit={commitQuery}
            value={queryUrlValue}
          />
        </label>
        <label className="space-y-1 text-sm font-medium text-ink">
          Status
          <select
            className="w-full rounded-control border border-line bg-surface px-3 py-2 font-normal"
            onChange={(event) => setFilter('status', event.target.value)}
            value={filterValues.get('status') ?? ''}
          >
            <option value="">All statuses</option>
            <option value="queued">Queued</option>
            <option value="processing">Processing</option>
            <option value="processed">Processed</option>
            <option value="failed">Failed</option>
          </select>
        </label>
        <label className="space-y-1 text-sm font-medium text-ink">
          Review state
          <select
            className="w-full rounded-control border border-line bg-surface px-3 py-2 font-normal"
            onChange={(event) => setFilter('review_state', event.target.value)}
            value={filterValues.get('review_state') ?? ''}
          >
            <option value="">All review states</option>
            <option value="pending">Needs review</option>
            <option value="reviewed">Reviewed</option>
            <option value="not_required">Not required</option>
          </select>
        </label>
        <label className="space-y-1 text-sm font-medium text-ink">
          Sort by
          <select
            className="w-full rounded-control border border-line bg-surface px-3 py-2 font-normal"
            onChange={(event) => setFilter('sort', event.target.value)}
            value={filterValues.get('sort') ?? 'created_at'}
          >
            <option value="created_at">Created date</option>
            <option value="invoice_date">Invoice date</option>
            <option value="total">Total</option>
            <option value="supplier_name">Supplier</option>
            <option value="original_filename">File name</option>
          </select>
        </label>
        <label className="space-y-1 text-sm font-medium text-ink">
          Invoice date from
          <input
            className="w-full rounded-control border border-line bg-surface px-3 py-2 font-normal"
            onChange={(event) => setFilter('date_from', event.target.value)}
            type="date"
            value={filterValues.get('date_from') ?? ''}
          />
        </label>
        <label className="space-y-1 text-sm font-medium text-ink">
          Invoice date to
          <input
            className="w-full rounded-control border border-line bg-surface px-3 py-2 font-normal"
            onChange={(event) => setFilter('date_to', event.target.value)}
            type="date"
            value={filterValues.get('date_to') ?? ''}
          />
        </label>
        <label className="space-y-1 text-sm font-medium text-ink">
          Order
          <select
            className="w-full rounded-control border border-line bg-surface px-3 py-2 font-normal"
            onChange={(event) => setFilter('order', event.target.value)}
            value={filterValues.get('order') ?? 'desc'}
          >
            <option value="desc">Descending</option>
            <option value="asc">Ascending</option>
          </select>
        </label>
      </section>

      {loading && !data && <Loading message="Loading documents…" />}
      {loading && data && !completionRefresh && (
        <Loading message="Refreshing documents…" />
      )}
      {requestError && (
        <div className="space-y-3">
          <ErrorState title="Could not load documents" message={requestError} />
          <button
            className="rounded-control border border-line bg-surface px-4 py-2 text-sm font-medium text-ink"
            onClick={() => setRetry((current) => current + 1)}
            type="button"
          >
            Retry
          </button>
        </div>
      )}

      {!loading && !requestError && data?.items.length === 0 && (
        noMatches ? (
          <div className="space-y-4">
            <EmptyState description="No documents match these filters." />
            <button
              className="rounded-control border border-line bg-surface px-4 py-2 text-sm font-medium text-ink"
              onClick={clearFilters}
              type="button"
            >
              Clear filters
            </button>
          </div>
        ) : (
          <div className="space-y-4">
            <EmptyState description="No documents have been uploaded yet." />
            <Link
              className="inline-flex rounded-control bg-accent px-4 py-2 text-sm font-semibold text-accent-foreground"
              to="/upload"
            >
              Upload your first document
            </Link>
          </div>
        )
      )}

      {data &&
        data.items.length > 0 &&
        (!requestError || completionRefresh) && (
          <>
            <div className="overflow-x-auto rounded-card border border-line bg-surface">
              <table className="min-w-[1100px] w-full border-collapse text-left text-sm">
                <thead className="bg-soft text-xs uppercase tracking-wide text-muted">
                  <tr>
                    <th className="px-4 py-3" scope="col">
                      File name
                    </th>
                    <th className="px-4 py-3" scope="col">
                      Status
                    </th>
                    <th className="px-4 py-3" scope="col">
                      Review state
                    </th>
                    <th className="px-4 py-3" scope="col">
                      Supplier
                    </th>
                    <th className="px-4 py-3" scope="col">
                      Invoice number
                    </th>
                    <th className="px-4 py-3" scope="col">
                      Date
                    </th>
                    <th className="px-4 py-3" scope="col">
                      Total
                    </th>
                    <th className="px-4 py-3" scope="col">
                      Issues
                    </th>
                    <th className="px-4 py-3" scope="col">
                      Failure reason
                    </th>
                  </tr>
                </thead>
                <tbody className="divide-y divide-line">
                  {data.items.map((document) => (
                    <tr key={document.id}>
                      <td className="max-w-56 px-4 py-3 font-medium">
                        <Link
                          className="break-all text-accent underline underline-offset-2"
                          to={`/documents/${document.id}`}
                        >
                          {document.original_filename}
                        </Link>
                      </td>
                      <td className="px-4 py-3">
                        <DocumentStatusCell
                          document={document}
                          onFinished={handleFinished}
                        />
                      </td>
                      <td className="px-4 py-3">
                        <StatusBadge
                          kind="review"
                          value={document.review_state}
                        />
                      </td>
                      <td className="px-4 py-3">
                        {document.invoice?.supplier_name ?? '—'}
                      </td>
                      <td className="px-4 py-3">
                        {document.invoice?.invoice_number ?? '—'}
                      </td>
                      <td className="px-4 py-3">
                        {document.invoice?.invoice_date ?? '—'}
                      </td>
                      <td className="px-4 py-3">{formatTotal(document)}</td>
                      <td className="whitespace-nowrap px-4 py-3">
                        {formatIssueCounts(document)}
                      </td>
                      <td className="max-w-64 px-4 py-3 text-danger">
                        {document.error_message ?? '—'}
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
            <div className="flex flex-wrap items-center justify-between gap-3 text-sm text-muted">
              <p>
                Showing {(page - 1) * PAGE_SIZE + 1}–
                {Math.min(page * PAGE_SIZE, data.total)} of {data.total}
              </p>
              <div className="flex gap-2">
                <button
                  className="rounded-control border border-line bg-surface px-3 py-2 text-ink disabled:opacity-50"
                  disabled={page <= 1}
                  onClick={() => updatePage(page - 1)}
                  type="button"
                >
                  Previous
                </button>
                <button
                  className="rounded-control border border-line bg-surface px-3 py-2 text-ink disabled:opacity-50"
                  disabled={page >= totalPages}
                  onClick={() => updatePage(page + 1)}
                  type="button"
                >
                  Next
                </button>
              </div>
            </div>
          </>
        )}
    </section>
  )
}

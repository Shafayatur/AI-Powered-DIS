import { useCallback, useEffect, useMemo, useState } from 'react'
import type { FormEvent, ReactNode } from 'react'
import { Link, useSearchParams } from 'react-router-dom'
import { ApiError, searchDocuments } from '../api/client'
import type {
  DocumentSummary,
  SearchParams,
  SearchResponse,
} from '../api/types'
import { StatusBadge } from '../components/StatusBadge'
import { EmptyState, ErrorState, Loading } from '../components/feedback'

type SearchMode = NonNullable<SearchParams['mode']>

type SearchFormValues = {
  q: string
  mode: SearchMode
  status: string
  review_state: string
  supplier: string
  invoice_number: string
  currency: string
  date_from: string
  date_to: string
  min_total: string
  max_total: string
  issue_code: string
}

type SearchError = {
  key: string
  title: string
  message: string
}

function formValuesFromQuery(query: URLSearchParams): SearchFormValues {
  const mode = query.get('mode')
  return {
    q: query.get('q') ?? '',
    mode:
      mode === 'keyword' || mode === 'semantic' || mode === 'hybrid'
        ? mode
        : 'hybrid',
    status: query.get('status') ?? '',
    review_state: query.get('review_state') ?? '',
    supplier: query.get('supplier') ?? '',
    invoice_number: query.get('invoice_number') ?? '',
    currency: query.get('currency') ?? '',
    date_from: query.get('date_from') ?? '',
    date_to: query.get('date_to') ?? '',
    min_total: query.get('min_total') ?? '',
    max_total: query.get('max_total') ?? '',
    issue_code: query.get('issue_code') ?? '',
  }
}

function searchParamsFromQuery(query: URLSearchParams): SearchParams | null {
  const values = formValuesFromQuery(query)
  const q = values.q.trim()
  if (!q) return null

  const params: SearchParams = { q, mode: values.mode }
  if (values.status) params.status = values.status
  if (values.review_state) params.review_state = values.review_state
  if (values.supplier) params.supplier = values.supplier
  if (values.invoice_number) params.invoice_number = values.invoice_number
  if (values.currency) params.currency = values.currency
  if (values.date_from) params.date_from = values.date_from
  if (values.date_to) params.date_to = values.date_to
  if (values.min_total) params.min_total = values.min_total
  if (values.max_total) params.max_total = values.max_total
  if (values.issue_code) params.issue_code = values.issue_code
  return params
}

function formatTotal(document: DocumentSummary): string {
  const total = document.invoice?.total
  if (total === null || total === undefined) return '—'
  const currency = document.invoice?.currency
  return currency ? `${total} ${currency}` : total
}

function renderSnippet(snippet: string): ReactNode[] {
  const parts: ReactNode[] = []
  const highlights = /\[\[([\s\S]*?)\]\]/g
  let cursor = 0
  let match: RegExpExecArray | null

  while ((match = highlights.exec(snippet)) !== null) {
    if (match.index > cursor) {
      parts.push(snippet.slice(cursor, match.index))
    }
    parts.push(
      <mark
        className="rounded-sm bg-highlight/20 px-0.5 text-ink"
        key={`match-${match.index}`}
      >
        {match[1]}
      </mark>,
    )
    cursor = highlights.lastIndex
  }

  if (cursor < snippet.length) parts.push(snippet.slice(cursor))
  return parts
}

function ResultCard({
  result,
}: {
  result: SearchResponse['items'][number]
}) {
  const { document } = result

  return (
    <article className="space-y-4 rounded-card border border-line bg-surface p-5">
      <div className="flex flex-wrap items-start justify-between gap-3">
        <div className="min-w-0 space-y-2">
          <Link
            className="break-all text-lg font-semibold text-accent underline underline-offset-2"
            to={`/documents/${document.id}`}
          >
            {document.original_filename}
          </Link>
          <div className="flex flex-wrap gap-2">
            <StatusBadge kind="status" value={document.status} />
            <StatusBadge kind="review" value={document.review_state} />
          </div>
        </div>
        <dl className="grid gap-x-5 gap-y-1 text-sm sm:grid-cols-2">
          <div>
            <dt className="inline text-muted">Supplier: </dt>
            <dd className="inline">{document.invoice?.supplier_name ?? '—'}</dd>
          </div>
          <div>
            <dt className="inline text-muted">Invoice number: </dt>
            <dd className="inline">
              {document.invoice?.invoice_number ?? '—'}
            </dd>
          </div>
          <div>
            <dt className="inline text-muted">Invoice date: </dt>
            <dd className="inline">{document.invoice?.invoice_date ?? '—'}</dd>
          </div>
          <div>
            <dt className="inline text-muted">Total: </dt>
            <dd className="inline">{formatTotal(document)}</dd>
          </div>
        </dl>
      </div>

      {result.snippet && (
        <p className="rounded-control bg-soft px-4 py-3 text-sm leading-6 text-ink">
          {renderSnippet(result.snippet)}
        </p>
      )}

      <div className="flex flex-wrap gap-x-5 gap-y-1 text-xs text-muted">
        <p>
          <span className="font-medium text-ink">Matched by: </span>
          {result.matched_by.length > 0
            ? result.matched_by
                .map((match) =>
                  match.replaceAll('_', ' ').replace(/\b\w/g, (letter) =>
                    letter.toUpperCase(),
                  ),
                )
                .join(', ')
            : '—'}
        </p>
        {result.similarity !== null && (
          <p>
            <span className="font-medium text-ink">Similarity: </span>
            {result.similarity.toFixed(2)}
          </p>
        )}
      </div>
    </article>
  )
}

export function SearchPage() {
  const [searchParams, setSearchParams] = useSearchParams()
  const queryString = searchParams.toString()
  const parsedParams = useMemo(
    () => searchParamsFromQuery(new URLSearchParams(queryString)),
    [queryString],
  )
  const [draft, setDraft] = useState<SearchFormValues>(() =>
    formValuesFromQuery(new URLSearchParams(queryString)),
  )
  const [syncedQueryString, setSyncedQueryString] = useState(queryString)
  if (queryString !== syncedQueryString) {
    setSyncedQueryString(queryString)
    setDraft(formValuesFromQuery(new URLSearchParams(queryString)))
  }

  const [responseState, setResponseState] = useState<{
    key: string
    response: SearchResponse
  } | null>(null)
  const [errorState, setErrorState] = useState<SearchError | null>(null)
  const [completedRequestKey, setCompletedRequestKey] = useState<string | null>(
    null,
  )
  const loading = Boolean(parsedParams) && completedRequestKey !== queryString
  const response =
    responseState?.key === queryString ? responseState.response : null
  const error = errorState?.key === queryString ? errorState : null

  useEffect(() => {
    if (!parsedParams) return

    let active = true
    searchDocuments(parsedParams)
      .then((result) => {
        if (!active) return
        setResponseState({ key: queryString, response: result })
        setErrorState(null)
        setCompletedRequestKey(queryString)
      })
      .catch((caught: unknown) => {
        if (!active) return
        setErrorState({
          key: queryString,
          title:
            caught instanceof ApiError && caught.code === 'SEARCH_UNAVAILABLE'
              ? 'Search unavailable'
              : 'Could not search documents',
          message:
            caught instanceof Error
              ? caught.message
              : 'Unable to search documents.',
        })
        setCompletedRequestKey(queryString)
      })

    return () => {
      active = false
    }
  }, [parsedParams, queryString])

  const updateDraft = useCallback(
    (field: keyof SearchFormValues, value: string) => {
      setDraft((current) => ({ ...current, [field]: value }))
    },
    [],
  )

  const handleSubmit = (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault()
    const values = { ...draft, q: draft.q.trim() }
    if (!values.q) {
      setSearchParams(new URLSearchParams())
      return
    }

    const params: SearchParams = { q: values.q, mode: values.mode }
    if (values.status) params.status = values.status
    if (values.review_state) params.review_state = values.review_state
    if (values.supplier) params.supplier = values.supplier
    if (values.invoice_number) params.invoice_number = values.invoice_number
    if (values.currency) params.currency = values.currency
    if (values.date_from) params.date_from = values.date_from
    if (values.date_to) params.date_to = values.date_to
    if (values.min_total) params.min_total = values.min_total
    if (values.max_total) params.max_total = values.max_total
    if (values.issue_code) params.issue_code = values.issue_code

    const next = new URLSearchParams()
    for (const [key, value] of Object.entries(params)) {
      if (value !== undefined && value !== '') next.set(key, String(value))
    }
    setSearchParams(next)
  }

  const hasQuery = Boolean(parsedParams)

  return (
    <section className="space-y-6">
      <div>
        <h1 className="text-3xl font-semibold tracking-tight text-ink">
          Search documents
        </h1>
      </div>

      <form
        className="space-y-4 rounded-card border border-line bg-surface p-4"
        onSubmit={handleSubmit}
      >
        <div className="grid gap-4 sm:grid-cols-2 lg:grid-cols-4">
          <label className="space-y-1 text-sm font-medium text-ink sm:col-span-2">
            Query
            <input
              className="w-full rounded-control border border-line bg-surface px-3 py-2 font-normal"
              onChange={(event) => updateDraft('q', event.target.value)}
              placeholder="Search invoice content"
              type="search"
              value={draft.q}
            />
          </label>
          <label className="space-y-1 text-sm font-medium text-ink">
            Search mode
            <select
              className="w-full rounded-control border border-line bg-surface px-3 py-2 font-normal"
              onChange={(event) => updateDraft('mode', event.target.value)}
              value={draft.mode}
            >
              <option value="hybrid">Hybrid</option>
              <option value="keyword">Keyword</option>
              <option value="semantic">Semantic</option>
            </select>
          </label>
          <label className="space-y-1 text-sm font-medium text-ink">
            Status
            <select
              className="w-full rounded-control border border-line bg-surface px-3 py-2 font-normal"
              onChange={(event) => updateDraft('status', event.target.value)}
              value={draft.status}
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
              onChange={(event) => updateDraft('review_state', event.target.value)}
              value={draft.review_state}
            >
              <option value="">All review states</option>
              <option value="pending">Needs review</option>
              <option value="reviewed">Reviewed</option>
              <option value="not_required">Not required</option>
            </select>
          </label>
          <label className="space-y-1 text-sm font-medium text-ink">
            Supplier
            <input
              className="w-full rounded-control border border-line bg-surface px-3 py-2 font-normal"
              onChange={(event) => updateDraft('supplier', event.target.value)}
              value={draft.supplier}
            />
          </label>
          <label className="space-y-1 text-sm font-medium text-ink">
            Invoice number
            <input
              className="w-full rounded-control border border-line bg-surface px-3 py-2 font-normal"
              onChange={(event) =>
                updateDraft('invoice_number', event.target.value)
              }
              value={draft.invoice_number}
            />
          </label>
          <label className="space-y-1 text-sm font-medium text-ink">
            Currency
            <input
              className="w-full rounded-control border border-line bg-surface px-3 py-2 font-normal"
              onChange={(event) => updateDraft('currency', event.target.value)}
              value={draft.currency}
            />
          </label>
          <label className="space-y-1 text-sm font-medium text-ink">
            Invoice date from
            <input
              className="w-full rounded-control border border-line bg-surface px-3 py-2 font-normal"
              onChange={(event) => updateDraft('date_from', event.target.value)}
              type="date"
              value={draft.date_from}
            />
          </label>
          <label className="space-y-1 text-sm font-medium text-ink">
            Invoice date to
            <input
              className="w-full rounded-control border border-line bg-surface px-3 py-2 font-normal"
              onChange={(event) => updateDraft('date_to', event.target.value)}
              type="date"
              value={draft.date_to}
            />
          </label>
          <label className="space-y-1 text-sm font-medium text-ink">
            Minimum total
            <input
              className="w-full rounded-control border border-line bg-surface px-3 py-2 font-normal"
              inputMode="decimal"
              onChange={(event) => updateDraft('min_total', event.target.value)}
              value={draft.min_total}
            />
          </label>
          <label className="space-y-1 text-sm font-medium text-ink">
            Maximum total
            <input
              className="w-full rounded-control border border-line bg-surface px-3 py-2 font-normal"
              inputMode="decimal"
              onChange={(event) => updateDraft('max_total', event.target.value)}
              value={draft.max_total}
            />
          </label>
          <label className="space-y-1 text-sm font-medium text-ink">
            Issue code
            <input
              className="w-full rounded-control border border-line bg-surface px-3 py-2 font-normal"
              onChange={(event) => updateDraft('issue_code', event.target.value)}
              value={draft.issue_code}
            />
          </label>
        </div>
        <button
          className="rounded-control bg-accent px-4 py-2 text-sm font-semibold text-accent-foreground disabled:opacity-50"
          disabled={!draft.q.trim()}
          type="submit"
        >
          Search
        </button>
      </form>

      {!hasQuery && (
        <EmptyState description="Enter a query and select Search to find matching documents." />
      )}
      {loading && <Loading message="Searching documents…" />}
      {error && <ErrorState title={error.title} message={error.message} />}
      {response?.warnings.length ? (
        <div
          aria-label="Search warnings"
          className="space-y-1 rounded-card border border-warning/40 bg-warning/10 p-4 text-sm text-ink"
          role="status"
        >
          <p className="font-semibold">Search warnings</p>
          <ul className="list-inside list-disc">
            {response.warnings.map((warning, index) => (
              <li key={`${warning}-${index}`}>{warning}</li>
            ))}
          </ul>
        </div>
      ) : null}
      {response && response.items.length === 0 && (
        <EmptyState description="No matching documents were found." />
      )}
      {response && response.items.length > 0 && (
        <section aria-label="Search results" className="space-y-4">
          <h2 className="text-lg font-semibold text-ink">
            {response.items.length}{' '}
            {response.items.length === 1 ? 'result' : 'results'}
          </h2>
          {response.items.map((result) => (
            <ResultCard key={result.document.id} result={result} />
          ))}
        </section>
      )}
    </section>
  )
}

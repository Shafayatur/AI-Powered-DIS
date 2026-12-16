import type {
  CorrectDocumentFieldsRequest,
  DocumentDetail,
  DocumentList,
  DocumentListParams,
  DocumentStatus,
  ErrorEnvelope,
  EventOut,
  ExtractionVersionOut,
  PageOut,
  ReprocessResponse,
  SearchParams,
  SearchResponse,
  StatsResponse,
  UploadResponse,
} from './types'

const API_BASE_URL = (
  import.meta.env.VITE_API_BASE_URL || 'http://localhost:8000/api'
).replace(/\/+$/, '')
const API_KEY = import.meta.env.VITE_API_KEY ?? ''

export class ApiError extends Error {
  readonly status: number
  readonly code: string

  constructor(
    status: number,
    code: string,
    message: string,
  ) {
    super(message)
    this.name = 'ApiError'
    this.status = status
    this.code = code
  }
}

function withQuery(path: string, params: object): string {
  const search = new URLSearchParams()
  for (const [key, value] of Object.entries(params)) {
    if (value !== undefined && value !== null && value !== '') {
      search.set(key, String(value))
    }
  }
  const query = search.toString()
  return query ? `${path}?${query}` : path
}

function apiUrl(path: string): string {
  const normalizedPath = path.startsWith('/') ? path : `/${path}`
  const apiBase = API_BASE_URL.endsWith('/api')
    ? API_BASE_URL
    : `${API_BASE_URL}/api`
  return `${apiBase}${normalizedPath}`
}

async function request(path: string, init: RequestInit = {}): Promise<Response> {
  const headers = new Headers(init.headers)
  headers.set('X-API-Key', API_KEY)

  try {
    return await fetch(apiUrl(path), { ...init, headers })
  } catch {
    throw new ApiError(0, 'NETWORK_ERROR', 'Unable to reach the API.')
  }
}

async function apiError(response: Response): Promise<ApiError> {
  let payload: ErrorEnvelope | undefined
  try {
    payload = (await response.json()) as ErrorEnvelope
  } catch {
    payload = undefined
  }
  return new ApiError(
    response.status,
    payload?.error?.code ?? 'HTTP_ERROR',
    payload?.error?.message ?? 'The request failed.',
  )
}

async function requestJson<T>(path: string, init?: RequestInit): Promise<T> {
  const response = await request(path, init)
  if (!response.ok) throw await apiError(response)
  return (await response.json()) as T
}

export function uploadDocuments(files: File[] | FileList): Promise<UploadResponse> {
  const formData = new FormData()
  for (const file of Array.from(files)) {
    formData.append('files', file)
  }
  return request('/documents', {
    method: 'POST',
    body: formData,
  }).then(async (response) => {
    if (response.status === 400) {
      const payload: unknown = await response.clone().json().catch(() => undefined)
      if (
        typeof payload === 'object' &&
        payload !== null &&
        'items' in payload &&
        Array.isArray(payload.items)
      ) {
        return payload as UploadResponse
      }
    }
    if (!response.ok) throw await apiError(response)
    return (await response.json()) as UploadResponse
  })
}

export function listDocuments(
  params: DocumentListParams = {},
): Promise<DocumentList> {
  return requestJson<DocumentList>(
    withQuery('/documents', params),
  )
}

export function getDocument(id: string): Promise<DocumentDetail> {
  return requestJson<DocumentDetail>(`/documents/${encodeURIComponent(id)}`)
}

export function getDocumentStatus(id: string): Promise<DocumentStatus> {
  return requestJson<DocumentStatus>(
    `/documents/${encodeURIComponent(id)}/status`,
  )
}

export function getDocumentText(id: string): Promise<PageOut[]> {
  return requestJson<PageOut[]>(`/documents/${encodeURIComponent(id)}/text`)
}

export function getDocumentEvents(id: string): Promise<EventOut[]> {
  return requestJson<EventOut[]>(`/documents/${encodeURIComponent(id)}/events`)
}

export function getExtractions(id: string): Promise<ExtractionVersionOut[]> {
  return requestJson<ExtractionVersionOut[]>(
    `/documents/${encodeURIComponent(id)}/extractions`,
  )
}

export async function getDocumentFile(id: string): Promise<Blob> {
  const path = `/documents/${encodeURIComponent(id)}/file`
  const response = await request(path)
  if (!response.ok) throw await apiError(response)
  return response.blob()
}

export function correctDocumentFields(
  id: string,
  correction: CorrectDocumentFieldsRequest,
): Promise<DocumentDetail> {
  return requestJson<DocumentDetail>(
    `/documents/${encodeURIComponent(id)}/fields`,
    {
      method: 'PATCH',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(correction),
    },
  )
}

export function reviewDocument(id: string): Promise<DocumentDetail> {
  return requestJson<DocumentDetail>(
    `/documents/${encodeURIComponent(id)}/review`,
    { method: 'POST' },
  )
}

export function reprocessDocument(
  id: string,
  force = false,
): Promise<ReprocessResponse> {
  return requestJson<ReprocessResponse>(
    `/documents/${encodeURIComponent(id)}/reprocess`,
    {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ force }),
    },
  )
}

export function getStats(): Promise<StatsResponse> {
  return requestJson<StatsResponse>('/stats')
}

export function searchDocuments(
  params: SearchParams,
): Promise<SearchResponse> {
  return requestJson<SearchResponse>(withQuery('/search', params))
}

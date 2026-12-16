import { beforeEach, describe, expect, it, vi } from 'vitest'
import { ApiError, getStats, uploadDocuments } from './client'

const fetchMock = vi.fn<typeof fetch>()

beforeEach(() => {
  fetchMock.mockReset()
  vi.stubGlobal('fetch', fetchMock)
})

describe('API client', () => {
  it('sends the API key header', async () => {
    fetchMock.mockResolvedValue(
      new Response(JSON.stringify({ total_documents: 0 }), { status: 200 }),
    )

    await getStats()

    const requestInit = fetchMock.mock.calls[0]?.[1]
    const headers = new Headers(requestInit?.headers)
    expect(headers.has('X-API-Key')).toBe(true)
    expect(headers.get('X-API-Key')).toBe(import.meta.env.VITE_API_KEY ?? '')
  })

  it('maps the backend error envelope to ApiError', async () => {
    fetchMock.mockResolvedValue(
      new Response(
        JSON.stringify({
          error: { code: 'UNAUTHORIZED', message: 'A valid API key is required.' },
        }),
        { status: 401 },
      ),
    )

    const error = await getStats().catch((caught: unknown) => caught)
    expect(error).toBeInstanceOf(ApiError)
    expect(error).toMatchObject({
      status: 401,
      code: 'UNAUTHORIZED',
      message: 'A valid API key is required.',
    })
  })

  it('maps fetch failures to NETWORK_ERROR', async () => {
    fetchMock.mockRejectedValue(new TypeError('fetch failed'))

    const error = await getStats().catch((caught: unknown) => caught)
    expect(error).toBeInstanceOf(ApiError)
    expect(error).toMatchObject({
      status: 0,
      code: 'NETWORK_ERROR',
    })
  })

  it('does not set Content-Type for multipart uploads', async () => {
    fetchMock.mockResolvedValue(
      new Response(JSON.stringify({ items: [] }), { status: 202 }),
    )

    await uploadDocuments([new File(['document'], 'invoice.pdf')])

    const [url, requestInit] = fetchMock.mock.calls[0] ?? []
    const headers = new Headers(requestInit?.headers)
    expect(url).toMatch(/\/api\/documents$/)
    expect(requestInit?.body).toBeInstanceOf(FormData)
    expect(headers.has('Content-Type')).toBe(false)
    expect(headers.has('X-API-Key')).toBe(true)
  })

  it('returns per-file upload results when every file is rejected with status 400', async () => {
    const uploadResponse = {
      items: [
        {
          filename: 'invoice.exe',
          id: null,
          status: null,
          error: {
            code: 'UNSUPPORTED_FILE_TYPE',
            message: 'This file type is not supported.',
          },
          same_content_as: [],
        },
      ],
    }
    fetchMock.mockResolvedValue(
      new Response(JSON.stringify(uploadResponse), { status: 400 }),
    )

    await expect(
      uploadDocuments([new File(['document'], 'invoice.exe')]),
    ).resolves.toEqual(uploadResponse)
  })
})

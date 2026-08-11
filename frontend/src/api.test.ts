import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import {
  API_BASE,
  apiGet,
  apiJson,
  apiUpload,
  contentUrl,
  envelopeExportUrl,
  originalContentUrl,
} from './api'

// api.ts reads document.head.dataset.requesttoken and calls fetch; both are
// stubbed here so the client can be tested without a DOM or a network.
function jsonResponse(body: unknown, ok = true, status = 200): Response {
  return {
    ok,
    status,
    json: async () => body,
  } as unknown as Response
}

beforeEach(() => {
  ;(globalThis as Record<string, unknown>).document = {
    head: { dataset: { requesttoken: 'tok-123' } },
  }
})

afterEach(() => {
  vi.restoreAllMocks()
  delete (globalThis as Record<string, unknown>).document
})

describe('apiGet', () => {
  it('requests the proxy path and returns parsed JSON', async () => {
    const fetchMock = vi.fn().mockResolvedValue(jsonResponse([{ id: 1 }]))
    vi.stubGlobal('fetch', fetchMock)

    const result = await apiGet<{ id: number }[]>('/envelopes')
    expect(result).toEqual([{ id: 1 }])
    expect(fetchMock).toHaveBeenCalledWith(`${API_BASE}/envelopes`, expect.anything())
  })

  it('sends the Nextcloud requesttoken header', async () => {
    const fetchMock = vi.fn().mockResolvedValue(jsonResponse([]))
    vi.stubGlobal('fetch', fetchMock)

    await apiGet('/envelopes')
    const headers = fetchMock.mock.calls[0][1].headers as Record<string, string>
    expect(headers.requesttoken).toBe('tok-123')
  })

  it('throws with the backend detail on an error response', async () => {
    vi.stubGlobal(
      'fetch',
      vi.fn().mockResolvedValue(jsonResponse({ detail: 'not the owner' }, false, 403)),
    )
    await expect(apiGet('/envelopes/1')).rejects.toThrow(/403: not the owner/)
  })

  it('still throws when the error body is not JSON', async () => {
    vi.stubGlobal(
      'fetch',
      vi.fn().mockResolvedValue({
        ok: false,
        status: 500,
        json: async () => {
          throw new Error('no body')
        },
      } as unknown as Response),
    )
    await expect(apiGet('/x')).rejects.toThrow(/HTTP 500/)
  })
})

describe('apiJson', () => {
  it('serializes the body and sets the JSON content type', async () => {
    const fetchMock = vi.fn().mockResolvedValue(jsonResponse({ id: 7 }))
    vi.stubGlobal('fetch', fetchMock)

    await apiJson('POST', '/envelopes', { title: 'Neu' })
    const init = fetchMock.mock.calls[0][1]
    expect(init.method).toBe('POST')
    expect(init.headers['Content-Type']).toBe('application/json')
    expect(init.body).toBe(JSON.stringify({ title: 'Neu' }))
  })
})

describe('apiUpload', () => {
  it('posts multipart form data without a JSON content type', async () => {
    const fetchMock = vi.fn().mockResolvedValue(jsonResponse({ ok: true }))
    vi.stubGlobal('fetch', fetchMock)
    // Minimal FormData/File stand-ins for the node test environment.
    vi.stubGlobal('FormData', class { append() {} } as unknown as typeof FormData)

    const file = { name: 'c.pdf' } as unknown as File
    await apiUpload('/validate', file)
    const init = fetchMock.mock.calls[0][1]
    expect(init.method).toBe('POST')
    expect(init.headers['Content-Type']).toBeUndefined()
  })
})

describe('contentUrl', () => {
  it('builds the document content path', () => {
    expect(contentUrl(42)).toBe(`${API_BASE}/documents/42/content`)
  })

  it('builds the original document content path', () => {
    expect(originalContentUrl(42)).toBe(`${API_BASE}/documents/42/content?original=true`)
  })
})

describe('envelopeExportUrl', () => {
  it('builds the owner export path', () => {
    expect(envelopeExportUrl(42)).toBe(`${API_BASE}/envelopes/42/export`)
  })
})

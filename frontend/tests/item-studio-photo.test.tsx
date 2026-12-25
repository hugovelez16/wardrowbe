import { readFileSync } from 'node:fs'
import { resolve } from 'node:path'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { act, fireEvent, render, renderHook, screen, waitFor } from '@testing-library/react'
import { NextIntlClientProvider } from 'next-intl'
import type { ReactNode } from 'react'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { toast } from 'sonner'
import { ItemDetailDialog } from '@/components/item-detail-dialog'
import { emptyApiGet } from './api-mocks'
import { api, ApiError } from '@/lib/api'
import { queryKeys } from '@/lib/hooks/query-keys'
import {
  tagProcessingLabel,
  useStudioPhoto,
  useStudioPhotoError,
} from '@/lib/hooks/use-items'
import type { Item, ItemListResponse } from '@/lib/types'

vi.unmock('next-intl')
vi.mock('@/lib/api', async (importOriginal) => ({
  ...(await importOriginal<typeof import('@/lib/api')>()),
  api: { get: vi.fn(), post: vi.fn(), patch: vi.fn(), delete: vi.fn() },
  setAccessToken: vi.fn(),
}))
vi.mock('sonner', () => ({ toast: { success: vi.fn(), error: vi.fn(), info: vi.fn() } }))

function catalog(namespace: string) {
  return JSON.parse(readFileSync(resolve(__dirname, '..', 'messages', 'en', `${namespace}.json`), 'utf8'))
}
const wardrobe = catalog('wardrobe')
const itemDetail = wardrobe.itemDetail

const itemId = crypto.randomUUID()
const otherItemId = crypto.randomUUID()
const studioUrl = `/items/${itemId}/studio-photo`

const baseItem = {
  id: itemId,
  type: 'shirt',
  status: 'ready',
  processing_kind: null,
  tags: { colors: ['navy'], style: [], season: [] },
  images: [],
  image_url: 'https://example.test/item-thumb.jpg?x=1',
  thumbnail_url: 'https://example.test/item-thumb-small.jpg',
  wear_count: 0,
  wears_since_wash: 0,
  effective_wash_interval: 3,
} as unknown as Item

type Features = { studio_photo?: boolean; background_removal?: boolean }

function makeClient(features: Features = { studio_photo: true }) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false }, mutations: { retry: false } } })
  client.setQueryData(queryKeys.features, {
    background_removal: true,
    max_upload_size_mb: 20,
    ai_ui_enabled: true,
    ...features,
  })
  return client
}

function wrapperFor(client: QueryClient) {
  const messages = Object.fromEntries(
    ['wardrobe', 'constants', 'common', 'errors'].map((ns) => [ns, catalog(ns)])
  )
  return function Wrapper({ children }: { children: ReactNode }) {
    return (
      <QueryClientProvider client={client}>
        <NextIntlClientProvider locale="en" messages={messages} onError={() => {}}>
          {children}
        </NextIntlClientProvider>
      </QueryClientProvider>
    )
  }
}

function renderDialog(client: QueryClient, overrides: Partial<Item> = {}) {
  const Wrapper = wrapperFor(client)
  const dialog = (props: Partial<Item>) => (
    <Wrapper>
      <ItemDetailDialog item={{ ...baseItem, ...props } as Item} open onOpenChange={() => {}} />
    </Wrapper>
  )
  const view = render(dialog(overrides))
  return { rerender: (next: Partial<Item>) => view.rerender(dialog(next)) }
}

const studioButton = () => screen.queryByRole('button', { name: itemDetail.titles.studioPhoto })

// Routes GET calls: the studio-photo error endpoint answers with `answer`, anything else is empty.
function answerStudioGet(answer: unknown) {
  vi.mocked(api.get).mockImplementation(async (url: string) =>
    url === studioUrl ? answer : emptyApiGet(url)
  )
}

beforeEach(() => {
  vi.mocked(api.get).mockReset()
  vi.mocked(api.get).mockImplementation(emptyApiGet)
  vi.mocked(api.post).mockReset()
  vi.mocked(api.post).mockResolvedValue({ status: 'queued', job_id: 'j1' })
  vi.mocked(toast.success).mockClear()
  vi.mocked(toast.error).mockClear()
})

describe('catalog keys for studio photo', () => {
  it('has the button label and one message per failure reason', () => {
    expect(itemDetail.titles.studioPhoto).toEqual(expect.any(String))
    for (const code of ['quota', 'blocked', 'network', 'failed']) {
      expect(itemDetail.studioPhotoError[code]).toEqual(expect.any(String))
    }
  })
})

describe('tagProcessingLabel with studio photo jobs', () => {
  it('reports studio_photo when the processing kind is studio_photo', () => {
    expect(tagProcessingLabel({ ai_started_at: null, processing_kind: 'studio_photo' })).toBe('studio_photo')
  })

  it('reports studio_photo even when an AI analysis start time is set', () => {
    expect(
      tagProcessingLabel({ ai_started_at: '2026-08-12T10:00:00Z', processing_kind: 'studio_photo' })
    ).toBe('studio_photo')
  })
})

describe('useStudioPhoto', () => {
  it('posts the studio photo request for the item', async () => {
    const client = makeClient()
    const { result } = renderHook(() => useStudioPhoto(), { wrapper: wrapperFor(client) })

    await act(() => result.current.mutateAsync(itemId))

    expect(vi.mocked(api.post).mock.calls[0][0]).toBe(studioUrl)
  })

  it('marks the item as processing a studio photo in the list and item caches', async () => {
    const client = makeClient()
    const listKey = queryKeys.items.list({}, 1, 20)
    client.setQueryData(listKey, {
      items: [baseItem, { ...baseItem, id: otherItemId }],
      total: 2,
      page: 1,
      page_size: 20,
      has_more: false,
    } as unknown as ItemListResponse)
    client.setQueryData<Item>(queryKeys.item(itemId), baseItem)

    const { result } = renderHook(() => useStudioPhoto(), { wrapper: wrapperFor(client) })
    await act(() => result.current.mutateAsync(itemId))

    const list = client.getQueryData<ItemListResponse>(listKey)!
    expect(list.items[0]).toMatchObject({ status: 'processing', processing_kind: 'studio_photo' })
    expect(list.items[1]).toMatchObject({ id: otherItemId, status: 'ready' })
    expect(client.getQueryData<Item>(queryKeys.item(itemId))).toMatchObject({
      status: 'processing',
      processing_kind: 'studio_photo',
    })
  })

  it('leaves the item untouched when the server refuses the request', async () => {
    vi.mocked(api.post).mockRejectedValue(
      new ApiError('Item is archived', 409, { detail: 'Item is archived', error_code: 'ITEM_ARCHIVED' })
    )
    const client = makeClient()
    client.setQueryData<Item>(queryKeys.item(itemId), baseItem)

    const { result } = renderHook(() => useStudioPhoto(), { wrapper: wrapperFor(client) })

    await expect(act(() => result.current.mutateAsync(itemId))).rejects.toThrow()
    expect(client.getQueryData<Item>(queryKeys.item(itemId))).toMatchObject({ status: 'ready' })
  })
})

describe('useStudioPhotoError', () => {
  it.each(['quota', 'blocked', 'network', 'failed'])('returns the %s reason from the endpoint', async (code) => {
    answerStudioGet({ error_code: code })

    const { result } = renderHook(() => useStudioPhotoError(itemId, true), { wrapper: wrapperFor(makeClient()) })

    await waitFor(() => expect(result.current.data?.error_code).toBe(code))
    expect(api.get).toHaveBeenCalledWith(studioUrl, expect.anything())
  })

  it('returns a null reason when the last job has no failure', async () => {
    answerStudioGet({ error_code: null })

    const { result } = renderHook(() => useStudioPhotoError(itemId, true), { wrapper: wrapperFor(makeClient()) })

    await waitFor(() => expect(result.current.isSuccess).toBe(true))
    expect(result.current.data?.error_code).toBeNull()
  })

  it('does not query the endpoint when disabled', async () => {
    answerStudioGet({ error_code: 'quota' })

    const { result } = renderHook(() => useStudioPhotoError(itemId, false), { wrapper: wrapperFor(makeClient()) })

    await act(async () => {})
    expect(result.current.data).toBeUndefined()
    expect(vi.mocked(api.get).mock.calls.map(([url]) => url)).not.toContain(studioUrl)
  })

  it('reports an error state when the endpoint fails', async () => {
    vi.mocked(api.get).mockImplementation(async (url: string) => {
      if (url === studioUrl) throw new ApiError('Service unavailable', 503, { detail: 'Service unavailable' })
      return emptyApiGet(url)
    })

    const { result } = renderHook(() => useStudioPhotoError(itemId, true), { wrapper: wrapperFor(makeClient()) })

    await waitFor(() => expect(result.current.isError).toBe(true))
  })

  it('reports an error state when the endpoint times out', async () => {
    vi.mocked(api.get).mockImplementation(async (url: string) => {
      if (url === studioUrl) throw new DOMException('Timed out', 'TimeoutError')
      return emptyApiGet(url)
    })

    const { result } = renderHook(() => useStudioPhotoError(itemId, true), { wrapper: wrapperFor(makeClient()) })

    await waitFor(() => expect(result.current.isError).toBe(true))
  })
})

describe('studio photo button in the item dialog', () => {
  it('is shown when the studio_photo feature is on', () => {
    renderDialog(makeClient({ studio_photo: true }))
    expect(studioButton()).toBeInTheDocument()
  })

  it('is hidden when the studio_photo feature is off', () => {
    renderDialog(makeClient({ studio_photo: false }))
    expect(studioButton()).not.toBeInTheDocument()
  })

  it('is hidden when the feature flag is missing from the server answer', () => {
    renderDialog(makeClient({ studio_photo: undefined }))
    expect(studioButton()).not.toBeInTheDocument()
  })

  it('is disabled while the item is processing', () => {
    renderDialog(makeClient(), { status: 'processing', processing_kind: 'background_removal' })
    expect(studioButton()).toBeDisabled()
  })

  it('is disabled when the item has no image', () => {
    renderDialog(makeClient(), { image_url: null as unknown as string })
    expect(studioButton()).toBeDisabled()
  })

  it('starts the studio photo job when pressed', async () => {
    renderDialog(makeClient())
    fireEvent.click(studioButton()!)

    await waitFor(() => expect(api.post).toHaveBeenCalled())
    expect(vi.mocked(api.post).mock.calls[0][0]).toBe(studioUrl)
  })
})

describe('studio photo failure notice in the item dialog', () => {
  it.each(['quota', 'blocked', 'network', 'failed'])('shows the translated %s reason', async (code) => {
    answerStudioGet({ error_code: code })
    renderDialog(makeClient())

    await waitFor(() =>
      expect(screen.getByRole('alert')).toHaveTextContent(itemDetail.studioPhotoError[code])
    )
  })

  it('shows the notice once a studio job ends with an error', async () => {
    answerStudioGet({ error_code: 'quota' })
    const { rerender } = renderDialog(makeClient(), { status: 'processing', processing_kind: 'studio_photo' })

    await act(async () => {})
    expect(screen.queryByRole('alert')).not.toBeInTheDocument()

    rerender({ status: 'ready', processing_kind: null })

    await waitFor(() =>
      expect(screen.getByRole('alert')).toHaveTextContent(itemDetail.studioPhotoError.quota)
    )
  })

  it('shows no notice when the last job has no failure', async () => {
    answerStudioGet({ error_code: null })
    renderDialog(makeClient())

    await act(async () => {})
    expect(screen.queryByRole('alert')).not.toBeInTheDocument()
  })
})

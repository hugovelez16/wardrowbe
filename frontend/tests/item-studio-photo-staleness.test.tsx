import { readFileSync } from 'node:fs'
import { resolve } from 'node:path'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { act, render, screen, waitFor } from '@testing-library/react'
import { NextIntlClientProvider } from 'next-intl'
import type { ReactNode } from 'react'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { ItemDetailDialog } from '@/components/item-detail-dialog'
import { emptyApiGet } from './api-mocks'
import { api } from '@/lib/api'
import { queryKeys } from '@/lib/hooks/query-keys'
import type { Item } from '@/lib/types'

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
const itemDetail = catalog('wardrobe').itemDetail

const itemId = crypto.randomUUID()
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

// The app-wide default staleness (lib/query-client.ts uses one minute), so a value
// cached a moment ago is not asked for again when the dialog re-enables the query.
function clientWithLongStaleTime() {
  const client = new QueryClient({
    defaultOptions: { queries: { retry: false, staleTime: 60_000 }, mutations: { retry: false } },
  })
  client.setQueryData(queryKeys.features, {
    background_removal: true,
    max_upload_size_mb: 20,
    ai_ui_enabled: true,
    studio_photo: true,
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

function renderDialog(client: QueryClient, overrides: Partial<Item>) {
  const Wrapper = wrapperFor(client)
  const dialog = (props: Partial<Item>) => (
    <Wrapper>
      <ItemDetailDialog item={{ ...baseItem, ...props } as Item} open onOpenChange={() => {}} />
    </Wrapper>
  )
  const view = render(dialog(overrides))
  return { rerender: (next: Partial<Item>) => view.rerender(dialog(next)) }
}

beforeEach(() => {
  vi.mocked(api.get).mockReset()
  vi.mocked(api.get).mockImplementation(emptyApiGet)
})

describe('studio photo failure notice with a long global staleTime', () => {
  it('asks for the reason again when a job ends within the staleTime window', async () => {
    vi.mocked(api.get).mockImplementation(async (url: string) =>
      url === studioUrl ? { error_code: 'quota' } : emptyApiGet(url)
    )
    const { rerender } = renderDialog(clientWithLongStaleTime(), {
      status: 'processing',
      processing_kind: 'studio_photo',
    })

    await act(async () => {})
    rerender({ status: 'ready', processing_kind: null })

    await waitFor(() =>
      expect(screen.getByRole('alert')).toHaveTextContent(itemDetail.studioPhotoError.quota)
    )
  })
})

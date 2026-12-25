import { fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { AddItemDialog } from '@/components/add-item-dialog';

const hooks = vi.hoisted(() => ({
  preview: { mutateAsync: vi.fn(), isPending: false },
  importLink: { mutateAsync: vi.fn(), isPending: false },
  createItem: { mutateAsync: vi.fn(), isPending: false },
  bulk: { mutateAsync: vi.fn(), isPending: false },
}));

vi.mock('@/lib/api', async (importOriginal) => ({
  ...(await importOriginal<typeof import('@/lib/api')>()),
  api: { get: vi.fn(async () => []), post: vi.fn(), patch: vi.fn(), delete: vi.fn() },
  setAccessToken: vi.fn(),
}));

vi.mock('@/lib/hooks/use-items', async (importOriginal) => ({
  ...(await importOriginal<typeof import('@/lib/hooks/use-items')>()),
  usePreviewLinkImport: () => hooks.preview,
  useImportLink: () => hooks.importLink,
  useCreateItem: () => hooks.createItem,
  useBulkCreateItems: () => hooks.bulk,
}));

const PRODUCT_URL = 'https://shop.example.test/products/linen-shirt';
const CANDIDATES = [
  'https://cdn.example.test/linen-1.jpg',
  'https://cdn.example.test/linen-2.jpg',
];

function renderDialog() {
  const client = new QueryClient({
    defaultOptions: { queries: { retry: false }, mutations: { retry: false } },
  });
  render(
    <QueryClientProvider client={client}>
      <AddItemDialog open onOpenChange={() => {}} />
    </QueryClientProvider>,
  );
}

function openLinkTab() {
  fireEvent.mouseDown(screen.getByRole('tab', { name: /link/i }));
  return screen.getByRole('tabpanel');
}

function saveButton(panel: HTMLElement) {
  return within(panel).getByRole('button', { name: /save|submit|import/i });
}

describe('AddItemDialog link import tab', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    hooks.preview.mutateAsync.mockResolvedValue({
      source_url: PRODUCT_URL,
      name: 'Linen Shirt',
      brand: 'Acme',
      images: CANDIDATES,
    });
    hooks.importLink.mutateAsync.mockResolvedValue({ id: 'new-item' });
  });

  it('previews the pasted link and fills name and brand from the result', async () => {
    renderDialog();
    const panel = openLinkTab();

    fireEvent.change(within(panel).getByRole('textbox'), {
      target: { value: PRODUCT_URL },
    });
    fireEvent.click(within(panel).getByRole('button', { name: 'link.fetch' }));

    await waitFor(() => {
      expect(hooks.preview.mutateAsync).toHaveBeenCalledWith(PRODUCT_URL);
    });
    expect(await within(panel).findByDisplayValue('Linen Shirt')).toBeTruthy();
    expect(within(panel).getByDisplayValue('Acme')).toBeTruthy();
  });

  it('lists every candidate image as a radio with an accessible image', async () => {
    renderDialog();
    const panel = openLinkTab();

    fireEvent.change(within(panel).getByRole('textbox'), {
      target: { value: PRODUCT_URL },
    });
    fireEvent.click(within(panel).getByRole('button', { name: 'link.fetch' }));

    const radios = await within(panel).findAllByRole('radio');
    expect(radios).toHaveLength(CANDIDATES.length);
    for (const url of CANDIDATES) {
      const img = panel.querySelector(`img[src="${url}"]`);
      expect(img).not.toBeNull();
      expect(img?.getAttribute('alt')).toBeTruthy();
    }
  });

  it('saves the chosen candidate with the url, image, name and brand', async () => {
    renderDialog();
    const panel = openLinkTab();

    fireEvent.change(within(panel).getByRole('textbox'), {
      target: { value: PRODUCT_URL },
    });
    fireEvent.click(within(panel).getByRole('button', { name: 'link.fetch' }));

    const radios = await within(panel).findAllByRole('radio');
    fireEvent.click(radios[1]);
    expect(radios[1].getAttribute('aria-checked')).toBe('true');

    await within(panel).findByDisplayValue('Linen Shirt');
    fireEvent.click(saveButton(panel));

    await waitFor(() => {
      expect(hooks.importLink.mutateAsync).toHaveBeenCalledWith(
        expect.objectContaining({
          url: PRODUCT_URL,
          image_url: CANDIDATES[1],
          name: 'Linen Shirt',
          brand: 'Acme',
        }),
      );
    });
  });

  it('shows an error and keeps the manual upload tab available when the preview fails', async () => {
    hooks.preview.mutateAsync.mockRejectedValue(new Error('upstream timeout'));
    renderDialog();
    const panel = openLinkTab();

    fireEvent.change(within(panel).getByRole('textbox'), {
      target: { value: PRODUCT_URL },
    });
    fireEvent.click(within(panel).getByRole('button', { name: 'link.fetch' }));

    expect(await screen.findByRole('alert')).toBeTruthy();
    expect(screen.getByTestId('link-fallback-hint')).toBeTruthy();

    fireEvent.mouseDown(screen.getByRole('tab', { name: 'singleItem' }));
    expect(screen.getByRole('tab', { name: 'singleItem' }).getAttribute('aria-selected')).toBe(
      'true',
    );
    expect(hooks.importLink.mutateAsync).not.toHaveBeenCalled();
  });
});

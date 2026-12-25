import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { act, renderHook, waitFor } from '@testing-library/react';
import type { ReactNode } from 'react';
import { beforeEach, expect, it, vi } from 'vitest';
import { DEFAULT_FILTERS, type Bbox } from '../../state/filters';
import type { View } from './requests';
import { useMapSearch } from './useMapSearch';

const view = (west: number, zoom = 12): View => ({
  bbox: [west, 52.4, west + 0.2, 52.6] as Bbox,
  zoom,
});
const answers: ((response: Response) => void)[] = [];
const places = (total: number, status = 200) =>
  new Response(JSON.stringify({ features: [], total, limit: 2000, offset: 0 }), { status });

const start = () => {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  const wrapper = ({ children }: { children: ReactNode }) => (
    <QueryClientProvider client={client}>{children}</QueryClientProvider>
  );
  return renderHook(({ at }) => useMapSearch(DEFAULT_FILTERS, at), {
    wrapper,
    initialProps: { at: view(13.3) },
  });
};

beforeEach(() => {
  answers.length = 0;
  vi.stubGlobal(
    'fetch',
    vi.fn(() => new Promise<Response>((resolve) => answers.push(resolve))),
  );
});

it('ignores an answer that arrives after a newer request', async () => {
  const { result, rerender } = start();
  await waitFor(() => expect(answers).toHaveLength(1));
  rerender({ at: view(13.6) });
  await waitFor(() => expect(answers).toHaveLength(2));
  await act(async () => answers[1]?.(places(0)));
  await waitFor(() => expect(result.current.data).toMatchObject({ total: 0 }));
  await act(async () => answers[0]?.(places(7)));
  expect(result.current.data).toMatchObject({ total: 0 });
});

it('reports a failure and asks again after the next pan', async () => {
  const { result, rerender } = start();
  await waitFor(() => expect(answers).toHaveLength(1));
  await act(async () => answers[0]?.(places(0, 500)));
  await waitFor(() => expect(result.current.failed).toBe(true));
  expect(answers).toHaveLength(1);
  rerender({ at: view(13.31) });
  await waitFor(() => expect(answers).toHaveLength(2));
  await act(async () => answers[1]?.(places(0)));
  await waitFor(() => expect(result.current.failed).toBe(false));
  rerender({ at: view(13.32) });
  expect(answers).toHaveLength(2);
});

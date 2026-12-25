import { beforeEach, expect, it, vi } from 'vitest';
import { loadBaseMap, STYLE_URLS } from './baseMap';

const style = { version: 8, sources: {}, layers: [] };
const serve = (...working: string[]) =>
  vi.stubGlobal(
    'fetch',
    vi.fn(async (url: string) =>
      working.includes(url)
        ? new Response(JSON.stringify(style))
        : new Response('', { status: 503 }),
    ),
  );

beforeEach(() => void vi.spyOn(console, 'warn').mockImplementation(() => undefined));

it('loads the style of the theme', async () => {
  serve(STYLE_URLS.main.dark);
  expect(await loadBaseMap('dark')).toEqual({ base: 'main', style });
});

it('falls back in the same theme', async () => {
  serve(STYLE_URLS.fallback.dark, STYLE_URLS.main.light);
  expect(await loadBaseMap('dark')).toEqual({ base: 'fallback', style });
});

it('skips the main style when its tiles are known to fail', async () => {
  serve(STYLE_URLS.main.light, STYLE_URLS.fallback.light);
  expect((await loadBaseMap('light', 'fallback')).base).toBe('fallback');
});

it('goes on without a base map', async () => {
  serve();
  expect(await loadBaseMap('light')).toEqual({ base: 'none', style: null });
});

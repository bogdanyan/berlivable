import type { StyleSpecification } from 'maplibre-gl';
import type { Theme } from '../../theme/theme';

/** `none`: no style could be loaded. Places still show, on a plain background. */
export type BaseMap = 'main' | 'fallback' | 'none';

export const STYLE_URLS: Record<Exclude<BaseMap, 'none'>, Record<Theme, string>> = {
  main: {
    light: 'https://sgx.geodatenzentrum.de/gdz_basemapde_vektor/styles/bm_web_col.json',
    dark: 'https://basemap.de/data/produkte/web_vektor/styles/bm_web_drk.json',
  },
  fallback: {
    light: 'https://tiles.openfreemap.org/styles/liberty',
    dark: 'https://tiles.openfreemap.org/styles/dark',
  },
};
const TIMEOUT_MS = 8000;

export const plainStyle = (background: string): StyleSpecification => ({
  version: 8,
  sources: {},
  layers: [{ id: 'plain', type: 'background', paint: { 'background-color': background } }],
});

async function fetchStyle(url: string): Promise<StyleSpecification> {
  const response = await fetch(url, { signal: AbortSignal.timeout(TIMEOUT_MS) });
  if (!response.ok) throw new Error(`${url}: ${response.status}`);
  const style = (await response.json()) as StyleSpecification;
  if (!Array.isArray(style.layers)) throw new Error(`${url}: not a map style`);
  return style;
}

/** The first style that loads, beginning with `first`. Never rejects. */
export async function loadBaseMap(
  theme: Theme,
  first: 'main' | 'fallback' = 'main',
): Promise<{ base: BaseMap; style: StyleSpecification | null }> {
  for (const base of first === 'main' ? (['main', 'fallback'] as const) : (['fallback'] as const)) {
    try {
      return { base, style: await fetchStyle(STYLE_URLS[base][theme]) };
    } catch (error) {
      console.warn('Base map style failed', error);
    }
  }
  return { base: 'none', style: null };
}

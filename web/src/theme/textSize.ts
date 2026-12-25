import { useSyncExternalStore } from 'react';

export const TEXT_SIZES = ['normal', 'large'] as const;
export type TextSize = (typeof TEXT_SIZES)[number];

/** Also read by the script in `index.html`, which applies the choice before the first paint. */
const STORAGE_KEY = 'textSize';

/** iOS shows body text in this size unless the person changed it. */
const IOS_DEFAULT_PX = 17;
/** The layout is tested up to this size. */
const MAX_SCALE = 2;

const listeners = new Set<() => void>();
const notify = () => listeners.forEach((listener) => listener());

function apply(size: string | null) {
  if (size === 'large') document.documentElement.dataset.textSize = size;
  else delete document.documentElement.dataset.textSize;
}

function subscribe(listener: () => void) {
  // Another tab changed the choice.
  const onStorage = (event: StorageEvent) => {
    if (event.key !== STORAGE_KEY) return;
    apply(event.newValue);
    notify();
  };
  listeners.add(listener);
  window.addEventListener('storage', onStorage);
  return () => {
    listeners.delete(listener);
    window.removeEventListener('storage', onStorage);
  };
}

const getTextSize = (): TextSize =>
  document.documentElement.dataset.textSize === 'large' ? 'large' : 'normal';

export function setTextSize(size: TextSize) {
  try {
    if (size === 'normal') localStorage.removeItem(STORAGE_KEY);
    else localStorage.setItem(STORAGE_KEY, size);
  } catch {
    // The choice then lasts until the page is reloaded.
  }
  apply(size);
  notify();
}

/** What the person chose. */
export const useTextSize = (): TextSize => useSyncExternalStore(subscribe, getTextSize);

/** How much larger than usual the text of iOS is. Never less than 1, so the default stays. */
export const systemTextScale = (bodyPx: number): number =>
  bodyPx > IOS_DEFAULT_PX ? Math.min(bodyPx / IOS_DEFAULT_PX, MAX_SCALE) : 1;

/** Only browsers on iOS know this property. Safari on a Mac has another default size. */
const isIos = () =>
  typeof CSS !== 'undefined' &&
  CSS.supports('-webkit-touch-callout', 'none') &&
  CSS.supports('font', '-apple-system-body');

function measure() {
  const probe = document.createElement('span');
  probe.style.cssText = 'position: absolute; visibility: hidden; font: -apple-system-body';
  document.body.append(probe);
  const scale = systemTextScale(parseFloat(getComputedStyle(probe).fontSize));
  probe.remove();
  document.documentElement.style.setProperty('--system-text-scale', String(scale));
}

/** Websites do not get the text size of iOS by themselves. `global.css` uses the result. */
export function followSystemTextSize() {
  if (!isIos()) return;
  measure();
  // The person may have been in the system settings.
  document.addEventListener('visibilitychange', () => {
    if (document.visibilityState === 'visible') measure();
  });
}

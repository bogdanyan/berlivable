import { useSyncExternalStore } from 'react';

export const THEMES = ['system', 'light', 'dark'] as const;
export type ThemeChoice = (typeof THEMES)[number];
export type Theme = 'light' | 'dark';

/** Also read by the script in `index.html`, which applies the choice before the first paint. */
const STORAGE_KEY = 'theme';

const listeners = new Set<() => void>();
const notify = () => listeners.forEach((listener) => listener());
const systemDark = () => window.matchMedia?.('(prefers-color-scheme: dark)');

/** Without a stored choice the theme is dark, as set in `index.html`. */
function apply(theme: string | null) {
  if (theme === 'system') delete document.documentElement.dataset.theme;
  else document.documentElement.dataset.theme = theme === 'light' ? 'light' : 'dark';
}

function subscribe(listener: () => void) {
  const query = systemDark();
  // Another tab changed the choice.
  const onStorage = (event: StorageEvent) => {
    if (event.key !== STORAGE_KEY) return;
    apply(event.newValue);
    notify();
  };
  listeners.add(listener);
  query?.addEventListener('change', listener);
  window.addEventListener('storage', onStorage);
  return () => {
    listeners.delete(listener);
    query?.removeEventListener('change', listener);
    window.removeEventListener('storage', onStorage);
  };
}

const getChoice = () =>
  (document.documentElement.dataset.theme as Theme | undefined) ?? ('system' as const);

const getTheme = (): Theme => {
  const choice = getChoice();
  if (choice !== 'system') return choice;
  return systemDark()?.matches ? 'dark' : 'light';
};

export function setTheme(choice: ThemeChoice) {
  try {
    localStorage.setItem(STORAGE_KEY, choice);
  } catch {
    // The choice then lasts until the page is reloaded.
  }
  apply(choice);
  notify();
}

/** What the person chose. */
export const useThemeChoice = (): ThemeChoice => useSyncExternalStore(subscribe, getChoice);

/** What is on screen now, for code that cannot use the CSS tokens. */
export const useTheme = (): Theme => useSyncExternalStore(subscribe, getTheme);

import { createInstance, type Resource } from 'i18next';
import { initReactI18next } from 'react-i18next';

export const LANGUAGES = ['de', 'en'] as const;
export type Language = (typeof LANGUAGES)[number];

const STORAGE_KEY = 'language';
const FALLBACK: Language = 'de';

const isLanguage = (value: string | null | undefined): value is Language =>
  LANGUAGES.some((language) => language === value);

// One namespace per file: `./de/home.json` is the namespace `home`.
const files = import.meta.glob<Record<string, unknown>>('./*/*.json', {
  eager: true,
  import: 'default',
});
const resources: Resource = {};
for (const [path, strings] of Object.entries(files)) {
  const [, language = '', namespace = ''] = path.replace('.json', '').split('/');
  (resources[language] ??= {})[namespace] = strings as Resource[string][string];
}
export { resources };

/** The stored choice, else the first supported browser language, else German. */
export function detectLanguage(): Language {
  let stored: string | null = null;
  try {
    stored = localStorage.getItem(STORAGE_KEY);
  } catch {
    // Storage can be blocked; the browser language still works.
  }
  if (isLanguage(stored)) return stored;
  return navigator.languages.map((tag) => tag.slice(0, 2)).find(isLanguage) ?? FALLBACK;
}

export const i18n = createInstance();

i18n.on('languageChanged', (language) => {
  document.documentElement.lang = language;
});

void i18n.use(initReactI18next).init({
  resources,
  lng: detectLanguage(),
  fallbackLng: FALLBACK,
  defaultNS: 'common',
  initAsync: false,
  interpolation: { escapeValue: false },
});

export async function setLanguage(language: Language): Promise<void> {
  try {
    localStorage.setItem(STORAGE_KEY, language);
  } catch {
    // The choice then lasts until the page is reloaded.
  }
  await i18n.changeLanguage(language);
}

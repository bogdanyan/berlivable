import { expect, test, vi } from 'vitest';
import { detectLanguage, resources, setLanguage } from '.';

const keys = (value: unknown, prefix = ''): string[] =>
  typeof value === 'object' && value !== null
    ? Object.entries(value).flatMap(([key, child]) => keys(child, `${prefix}/${key}`))
    : [prefix];

test('German and English have the same keys', () => {
  expect(keys(resources.de).length).toBeGreaterThan(0);
  expect(keys(resources.en).sort()).toEqual(keys(resources.de).sort());
});

test('the language comes from the choice, then the browser, then German', async () => {
  const languages = vi.spyOn(navigator, 'languages', 'get');
  languages.mockReturnValue(['fr-FR', 'en-GB', 'de']);
  expect(detectLanguage()).toBe('en');
  languages.mockReturnValue(['fr-FR']);
  expect(detectLanguage()).toBe('de');
  await setLanguage('en');
  expect(detectLanguage()).toBe('en');
  expect(document.documentElement.lang).toBe('en');
});

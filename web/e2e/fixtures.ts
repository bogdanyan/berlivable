import AxeBuilder from '@axe-core/playwright';
import { test as base, expect, type Page } from '@playwright/test';
import clusters from '../src/test/fixtures/clusters.json' with { type: 'json' };
import detail from '../src/test/fixtures/detail-toilet.json' with { type: 'json' };
import searchClusters from '../src/test/fixtures/search-clusters.json' with { type: 'json' };
import search from '../src/test/fixtures/search.json' with { type: 'json' };
import tags from '../src/test/fixtures/tags.json' with { type: 'json' };

const API: [RegExp, unknown][] = [
  [/\/tags$/, tags],
  [/\/clusters$/, clusters],
  [/\/utilities\/search\/clusters$/, searchClusters],
  [/\/utilities\/search$/, search],
  [/\/utilities\/\d+$/, detail],
];

/** Every test gets a page whose API answers from the unit test fixtures. */
export const test = base.extend<{ firstVisit: boolean }>({
  /** `test.use({ firstVisit: true })` shows the onboarding. */
  firstVisit: [false, { option: true }],
  page: async ({ page, firstVisit }, use) => {
    if (!firstVisit) await page.addInitScript(() => localStorage.setItem('onboarded', 'yes'));
    // The app starts dark. With the system's theme, `colorScheme` decides what a test sees.
    await page.addInitScript(() => {
      if (!localStorage.getItem('theme')) localStorage.setItem('theme', 'system');
    });
    // The base maps. No test may depend on the internet.
    await page.route(/^https:/, (route) => route.abort());
    await page.route('**/api/v1/**', (route) => {
      const path = new URL(route.request().url()).pathname;
      // The last match wins, because `/search/clusters` also ends in `/clusters`.
      const json = API.findLast(([pattern]) => pattern.test(path))?.[1];
      return json ? route.fulfill({ json }) : route.abort();
    });
    await use(page);
  },
});

/** Fails on the axe problems that keep people from using the page. */
export async function expectAccessible(page: Page) {
  const { violations } = await new AxeBuilder({ page }).analyze();
  expect(violations.filter(({ impact }) => impact === 'serious' || impact === 'critical')).toEqual(
    [],
  );
}

export { expect };

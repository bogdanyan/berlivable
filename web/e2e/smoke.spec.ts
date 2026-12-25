import AxeBuilder from '@axe-core/playwright';
import { expect, test } from '@playwright/test';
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

const PAGES = {
  '/': 'Orte in der Nähe',
  '/filters': 'Filter',
  '/map': 'Karte',
  '/places/1': 'Ort',
  '/suggest': 'Ort vorschlagen',
  '/settings': 'Einstellungen',
  '/nowhere': 'Seite nicht gefunden',
};

test.beforeEach(async ({ page }) => {
  await page.route('**/api/v1/**', (route) => {
    const path = new URL(route.request().url()).pathname;
    // The last match wins, because `/search/clusters` also ends in `/clusters`.
    const json = API.findLast(([pattern]) => pattern.test(path))?.[1];
    return json ? route.fulfill({ json }) : route.abort();
  });
});

for (const colorScheme of ['light', 'dark'] as const) {
  for (const [path, heading] of Object.entries(PAGES)) {
    test(`${path} loads without accessibility problems (${colorScheme})`, async ({ page }) => {
      await page.emulateMedia({ colorScheme });
      await page.goto(path);
      await expect(page.getByRole('heading', { level: 1 })).toHaveText(heading);
      const { violations } = await new AxeBuilder({ page }).analyze();
      expect(
        violations.filter(({ impact }) => impact === 'serious' || impact === 'critical'),
      ).toEqual([]);
    });
  }
}

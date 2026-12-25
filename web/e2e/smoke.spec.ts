import { expect, expectAccessible, test } from './fixtures';

const PAGES = {
  '/': 'Orte in der Nähe',
  '/filters': 'Filter',
  '/map': 'Karte',
  '/places/1': 'Öffentliche Toilette: Görlitzer Park',
  '/suggest': 'Ort vorschlagen',
  '/settings': 'Einstellungen',
  '/data-sources': 'Datenquellen',
  '/legal': 'Impressum und Datenschutz',
  '/nowhere': 'Seite nicht gefunden',
};

for (const colorScheme of ['light', 'dark'] as const) {
  for (const [path, heading] of Object.entries(PAGES)) {
    test(`${path} loads without accessibility problems (${colorScheme})`, async ({ page }) => {
      await page.emulateMedia({ colorScheme });
      await page.goto(path);
      await expect(page.getByRole('heading', { level: 1 })).toHaveText(heading);
      await expect(page.getByRole('main')).toHaveCount(1);
      await expectAccessible(page);
    });
  }
}

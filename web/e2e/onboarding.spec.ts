import type { Page } from '@playwright/test';
import { expect, expectAccessible, test } from './fixtures';

test.use({ firstVisit: true });

const heading = (page: Page) => page.getByRole('heading', { level: 1 });
const button = (page: Page, name: string) => page.getByRole('button', { name });
const INTRO = 'Alltagshilfe in Berlin auf einer Karte';
const HOME = 'Orte in der Nähe';

test('the introduction leads to the location question and is shown once', async ({
  page,
  context,
}) => {
  await context.grantPermissions(['geolocation']);
  await context.setGeolocation({ latitude: 52.52, longitude: 13.405 });
  await page.goto('/');
  await expect(heading(page)).toHaveText(INTRO);
  await expect(page.getByRole('main')).toHaveCount(1);
  await expectAccessible(page);
  await button(page, 'Weiter').click();
  await expect(heading(page)).toHaveText('Was ist in der Nähe?');
  await expect(heading(page)).toBeFocused();
  await expectAccessible(page);
  await button(page, 'Standort verwenden').click();
  await expect(heading(page)).toHaveText(HOME);
  await expect
    .poll(() => page.evaluate(() => [localStorage.onboarded, localStorage.location]))
    .toEqual(['yes', 'on']);
  await page.reload();
  await expect(heading(page)).toHaveText(HOME);
});

test('it can be skipped', async ({ page }) => {
  await page.goto('/');
  await button(page, 'Überspringen').click();
  await expect(heading(page)).toHaveText(HOME);
  await page.reload();
  await expect(heading(page)).toHaveText(HOME);
});

test('a link to a screen or a filtered list goes straight there', async ({ page }) => {
  for (const [path, title] of [
    ['/settings', 'Einstellungen'],
    ['/?tags=toilet', HOME],
  ] as const) {
    await page.goto(path);
    await expect(heading(page)).toHaveText(title);
  }
});

test('it works when storage is blocked', async ({ page }) => {
  await page.addInitScript(() =>
    Object.defineProperty(window, 'localStorage', {
      get: () => {
        throw new DOMException('blocked', 'SecurityError');
      },
    }),
  );
  await page.goto('/');
  await button(page, 'Weiter').click();
  await button(page, 'Nicht jetzt').click();
  await expect(heading(page)).toHaveText(HOME);
});

test('it fits a small phone with large text', async ({ page }) => {
  await page.setViewportSize({ width: 320, height: 568 });
  await page.goto('/');
  await expect(heading(page)).toHaveText(INTRO);
  await page.addStyleTag({ content: 'html { font-size: 200% }' });
  expect(
    await page.evaluate(() => document.documentElement.scrollWidth - window.innerWidth),
  ).toBeLessThanOrEqual(0);
});

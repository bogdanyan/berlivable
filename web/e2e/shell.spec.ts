import type { Page } from '@playwright/test';
import { expect, test } from './fixtures';

const PHONE = { width: 390, height: 844 };
const DESKTOP = { width: 1440, height: 900 };

const nav = (page: Page) => page.getByRole('navigation', { name: 'Hauptnavigation' });
const link = (page: Page, name: string) => nav(page).getByRole('link', { name });
const heading = (page: Page) => page.getByRole('heading', { level: 1 });

for (const [width, viewport] of Object.entries({ phone: PHONE, desktop: DESKTOP })) {
  test(`the navigation leads to every destination (${width})`, async ({ page }) => {
    await page.setViewportSize(viewport);
    await page.goto('/');
    for (const [name, path, title] of [
      ['Karte', '/map', 'Karte'],
      ['Vorschlagen', '/suggest', 'Ort vorschlagen'],
      ['Einstellungen', '/settings', 'Einstellungen'],
      ['Start', '/', 'Orte in der Nähe'],
    ] as const) {
      await link(page, name).click();
      await expect(page).toHaveURL(path);
      await expect(heading(page)).toHaveText(title);
      await expect(heading(page)).toBeFocused();
      await expect(nav(page).locator('[aria-current="page"]')).toHaveText(name);
    }
    await page.goBack();
    await expect(heading(page)).toHaveText('Einstellungen');
  });
}

test('the bar is at the bottom on a phone and at the side on a desktop', async ({ page }) => {
  await page.setViewportSize(PHONE);
  await page.goto('/');
  const bottom = await nav(page).boundingBox();
  expect(bottom?.width).toBe(PHONE.width);
  expect(bottom?.y).toBeGreaterThan(PHONE.height - 80);
  await page.setViewportSize({ width: 1024, height: 768 });
  const side = await nav(page).boundingBox();
  expect(side?.x).toBeLessThan(20);
  expect(side?.width).toBeLessThan(260);
});

test('a detail page covers the bar on a phone and keeps the side navigation', async ({ page }) => {
  await page.setViewportSize(PHONE);
  await page.goto('/filters');
  await expect(heading(page)).toHaveText('Filter');
  await expect(nav(page)).toBeHidden();
  await page.setViewportSize(DESKTOP);
  await expect(nav(page)).toBeVisible();
});

test('the filters survive every main link', async ({ page }) => {
  await page.goto('/?tags=toilet,wifi&sort=rating&at=2027-07-15T14:00');
  for (const name of ['Karte', 'Einstellungen', 'Start']) {
    await link(page, name).click();
    await expect(link(page, name)).toHaveAttribute('aria-current', 'page');
    const params = new URL(page.url()).searchParams;
    expect(Object.fromEntries(params)).toEqual({
      tags: 'toilet,wifi',
      sort: 'rating',
      at: '2027-07-15T14:00',
    });
  }
});

test('Back leads home from a shared link and otherwise to the previous page', async ({ page }) => {
  const back = page.getByRole('link', { name: 'Zurück' });
  await page.goto('/places/1?tags=toilet');
  await back.click();
  await expect(page).toHaveURL('/?tags=toilet');

  await page.goto('/gallery');
  await page.getByRole('link', { name: 'Auf der Karte' }).click();
  await expect(page).toHaveURL('/map');
  await page.goBack();
  await page.getByRole('link', { name: 'Datenquellen' }).click();
  await expect(page).toHaveURL('/settings');
  await page.goBack();
  await page.getByRole('link', { name: /Trinkbrunnen/ }).click();
  await expect(page).toHaveURL('/places/2');
  await back.click();
  await expect(page).toHaveURL('/gallery');
});

test('the scroll position starts at the top and comes back with Back', async ({ page }) => {
  await page.setViewportSize(PHONE);
  await page.goto('/gallery');
  const target = page.getByRole('link', { name: /Trinkbrunnen/ });
  await target.scrollIntoViewIfNeeded();
  const before = await page.evaluate(() => window.scrollY);
  expect(before).toBeGreaterThan(500);
  await target.click();
  await expect(heading(page)).toHaveText('Öffentliche Toilette: Görlitzer Park');
  await expect.poll(() => page.evaluate(() => window.scrollY)).toBe(0);
  await page.goBack();
  await expect
    .poll(async () => Math.abs((await page.evaluate(() => window.scrollY)) - before))
    .toBeLessThan(150);
});

test('the skip link moves the focus to the content', async ({ page, browserName }) => {
  test.skip(browserName === 'webkit', 'Safari tabs to links only with a system setting.');
  await page.goto('/');
  await page.keyboard.press('Tab');
  await expect(page.getByRole('link', { name: 'Zum Inhalt springen' })).toBeFocused();
  await page.keyboard.press('Enter');
  await expect(page.getByRole('main')).toBeFocused();
});

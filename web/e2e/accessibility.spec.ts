import type { Locator, Page } from '@playwright/test';
import { expect, expectAccessible, test } from './fixtures';

const rootSize = (page: Page) =>
  page.evaluate(() => parseFloat(getComputedStyle(document.documentElement).fontSize));
const overflow = (page: Page) =>
  page.evaluate(() => document.documentElement.scrollWidth - window.innerWidth);

test('large text is off by default, is stored and fits', async ({ page }) => {
  await page.setViewportSize({ width: 390, height: 844 });
  await page.goto('/settings');
  const group = page.getByRole('radiogroup', { name: 'Textgröße' });
  await expect(group.getByRole('radio', { name: 'Normal' })).toBeChecked();
  expect(await rootSize(page)).toBe(16);
  await group.getByText('Groß').click();
  expect(await rootSize(page)).toBe(20);
  for (const path of ['/settings', '/', '/map', '/places/1', '/filters', '/accessibility']) {
    await page.goto(path);
    await expect(page.getByRole('heading', { level: 1 })).toBeAttached();
    expect(await rootSize(page)).toBe(20);
    expect(await overflow(page), path).toBeLessThanOrEqual(0);
  }
});

test('the stored text size applies before the app starts', async ({ page }) => {
  await page.addInitScript(() => localStorage.setItem('textSize', 'large'));
  await page.route('**/src/main.tsx', (route) => route.abort());
  await page.goto('/');
  await expect(page.locator('html')).toHaveAttribute('data-text-size', 'large');
});

for (const colorScheme of ['light', 'dark'] as const) {
  test(`the accessibility page is accessible (${colorScheme})`, async ({ page }) => {
    await page.emulateMedia({ colorScheme });
    await page.goto('/accessibility');
    await expect(page.getByRole('heading', { level: 1 })).toHaveText('Barrierefreiheit');
    await expect(page.getByRole('link', { name: /Problem auf GitHub melden/ })).toHaveAttribute(
      'href',
      /github\.com\/.*\/issues$/,
    );
    await expectAccessible(page);
  });
}

test.describe('with the high-contrast colours of the system', () => {
  test.skip(({ browserName }) => browserName === 'webkit', 'Safari has no such mode.');
  test.use({ colorScheme: 'dark' });

  const look = (control: Locator) =>
    control.evaluate((element) =>
      [element, ...Array.from(element.children)].map((part) => {
        const { backgroundColor, borderWidth, borderColor } = getComputedStyle(part);
        return [backgroundColor, borderWidth, borderColor];
      }),
    );

  test('a selected control looks different', async ({ page }) => {
    await page.emulateMedia({ forcedColors: 'active' });
    await page.goto('/map?tags=toilet');
    const button = (name: string) => page.getByRole('button', { name, exact: true });
    await expect(button('Toilette')).toHaveAttribute('aria-pressed', 'true');
    expect(await look(button('Toilette'))).not.toEqual(await look(button('WLAN')));
    expect(await look(button('Jetzt geöffnet'))).not.toEqual(
      await look(button('Rollstuhlgerecht')),
    );

    const link = (name: string) => page.getByRole('link', { name, exact: true });
    expect(await look(link('Karte'))).not.toEqual(await look(link('Start')));

    await page.goto('/settings');
    const option = (name: string) => page.locator('label').filter({ hasText: name });
    expect(await look(option('Deutsch'))).not.toEqual(await look(option('English')));
  });
});

test('selecting a tag moves nothing', async ({ page }) => {
  await page.goto('/');
  const tile = page.getByRole('button', { name: 'Toilette finden' });
  const before = await tile.boundingBox();
  await tile.click();
  await expect(tile).toHaveAttribute('aria-pressed', 'true');
  expect(await tile.boundingBox()).toEqual(before);
});

test('the map of a phone held sideways gets the height of the brand header', async ({ page }) => {
  const map = page.getByRole('region', { name: /^Karte\. / });
  const header = page.getByRole('banner');
  await page.setViewportSize({ width: 390, height: 844 });
  await page.goto('/map');
  await expect(header).toBeVisible();
  await page.setViewportSize({ width: 844, height: 390 });
  await expect(header).toHaveCount(0);
  await expect(map).toBeVisible();
  // The whole map is in view, so a swipe on it does not compete with scrolling.
  const [box, nav] = [await map.boundingBox(), await page.getByRole('navigation').boundingBox()];
  expect(box?.height).toBeGreaterThan(190);
  expect((box?.y ?? 0) + (box?.height ?? 0)).toBeLessThanOrEqual((nav?.y ?? 0) + 1);
});

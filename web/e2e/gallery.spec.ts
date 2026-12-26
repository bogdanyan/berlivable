import { expect, expectAccessible, test } from './fixtures';

const THEMES = { light: 'Hell', dark: 'Dunkel' } as const;

for (const [theme, label] of Object.entries(THEMES)) {
  for (const width of [390, 1440]) {
    test(`the gallery is accessible and fits (${theme}, ${width} px)`, async ({ page }) => {
      await page.setViewportSize({ width, height: 900 });
      await page.goto('/gallery');
      await page.getByRole('radio', { name: label }).first().check({ force: true });
      await expect(page.locator('html')).toHaveAttribute('data-theme', theme);
      // Colours fade between themes; axe must see the final ones.
      await page.waitForTimeout(300);
      await expectAccessible(page);
      const overflow = () =>
        page.evaluate(() => document.documentElement.scrollWidth - window.innerWidth);
      expect(await overflow()).toBeLessThanOrEqual(0);
      await page.addStyleTag({ content: 'html { font-size: 200% }' });
      expect(await overflow()).toBeLessThanOrEqual(0);
    });
  }
}

test('controls are at least 44 px high', async ({ page }) => {
  await page.setViewportSize({ width: 390, height: 844 });
  await page.goto('/gallery');
  await expect(page.getByRole('heading', { level: 1 })).toBeVisible();
  const small = await page
    .locator(
      'main :is(a, button, select, input:not([type=radio], [role=switch]), label:has(input))',
    )
    .evaluateAll((elements) =>
      elements
        .filter((element) => element.getBoundingClientRect().height < 43.5)
        .map((element) => element.outerHTML.slice(0, 120)),
    );
  expect(small).toEqual([]);
});

test('theme and language survive a reload', async ({ page }) => {
  await page.emulateMedia({ colorScheme: 'light' });
  await page.goto('/gallery');
  const html = page.locator('html');
  const background = () => page.evaluate(() => getComputedStyle(document.body).backgroundColor);
  await expect(page.getByRole('heading', { level: 1 })).toHaveText('Galerie');
  await page.getByRole('radio', { name: 'Dunkel' }).first().check({ force: true });
  await page.getByRole('radio', { name: 'English' }).first().check({ force: true });
  await expect(html).toHaveAttribute('lang', 'en');

  await page.reload();
  await expect(page.getByRole('heading', { level: 1 })).toHaveText('Gallery');
  await expect(html).toHaveAttribute('data-theme', 'dark');
  await expect(html).toHaveAttribute('lang', 'en');
  expect(await background()).toBe('rgb(10, 14, 26)');

  await page.getByRole('radio', { name: 'System' }).first().check({ force: true });
  await expect(html).not.toHaveAttribute('data-theme');
  expect(await background()).toBe('rgb(246, 248, 251)');
});

test('the stored theme applies before the app starts', async ({ page }) => {
  await page.addInitScript(() => localStorage.setItem('theme', 'light'));
  await page.route('**/src/main.tsx', (route) => route.abort());
  await page.goto('/');
  await expect(page.locator('html')).toHaveAttribute('data-theme', 'light');
});

test('starts dark on a light system, until another theme is chosen', async ({ page }) => {
  await page.emulateMedia({ colorScheme: 'light' });
  await page.addInitScript(() => localStorage.removeItem('theme'));
  await page.goto('/gallery');
  await expect(page.getByRole('radio', { name: 'Dunkel' }).first()).toBeChecked();
  const background = () => page.evaluate(() => getComputedStyle(document.body).backgroundColor);
  expect(await background()).toBe('rgb(10, 14, 26)');
  await page.getByRole('radio', { name: 'System' }).first().check({ force: true });
  await expect.poll(background).toBe('rgb(246, 248, 251)');
  expect(await page.evaluate(() => localStorage.getItem('theme'))).toBe('system');
});

test('the switches work when storage is blocked', async ({ page }) => {
  await page.addInitScript(() =>
    Object.defineProperty(window, 'localStorage', {
      get: () => {
        throw new DOMException('blocked', 'SecurityError');
      },
    }),
  );
  await page.goto('/gallery');
  await page.getByRole('radio', { name: 'Dunkel' }).first().check({ force: true });
  await expect(page.locator('html')).toHaveAttribute('data-theme', 'dark');
  await page.getByRole('radio', { name: 'English' }).first().check({ force: true });
  await expect(page.locator('html')).toHaveAttribute('lang', 'en');
});

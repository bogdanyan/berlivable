import type { Page } from '@playwright/test';
import { expect, expectAccessible, test } from './fixtures';

const QUERY = '?tags=toilet&at=2027-07-15T14:00';
const FILTERS = { tags: 'toilet', at: '2027-07-15T14:00' };
const toggle = (page: Page) => page.getByRole('switch', { name: 'Standort verwenden' });
const params = (page: Page) => Object.fromEntries(new URL(page.url()).searchParams);

/** Replaces the browser's answer, which WebKit does not let a test refuse. */
const answerLocation = (page: Page, code: 1 | 2) =>
  page.addInitScript((value) => {
    Object.defineProperty(navigator, 'geolocation', {
      value: {
        clearWatch: () => undefined,
        watchPosition: (_: unknown, fail: (error: unknown) => void) =>
          fail({ code: value, PERMISSION_DENIED: 1 }),
      },
    });
  }, code);

test('language and theme keep the filters', async ({ page }) => {
  await page.goto(`/settings${QUERY}`);
  await page.getByText('Dunkel').click();
  await expect(page.locator('html')).toHaveAttribute('data-theme', 'dark');
  await page.getByText('English').click();
  await expect(page.getByRole('heading', { level: 1 })).toHaveText('Settings');
  expect(params(page)).toEqual(FILTERS);
  for (const [name, path] of [
    ['Data sources', '/data-sources'],
    ['Accessibility', '/accessibility'],
    ['Imprint and privacy', '/legal'],
  ] as const) {
    await page.getByRole('link', { name }).click();
    await expect(page.getByRole('heading', { level: 1 })).toHaveText(name);
    expect(new URL(page.url()).pathname).toBe(path);
    expect(params(page)).toEqual(FILTERS);
    await page.getByRole('link', { name: 'Back' }).click();
    await expect(page.getByRole('heading', { level: 1 })).toHaveText('Settings');
  }
});

test('the location is switched on and off', async ({ page, context }) => {
  await context.grantPermissions(['geolocation']);
  await context.setGeolocation({ latitude: 52.52, longitude: 13.405 });
  await page.goto('/settings');
  await expect(toggle(page)).not.toBeChecked();
  await toggle(page).click();
  await expect(page.getByText('Der Standort ist bekannt.')).toBeVisible();
  await expect(toggle(page)).toBeChecked();
  await toggle(page).click();
  await expect(toggle(page)).not.toBeChecked();
  await expect(page.getByText('Der Standort ist bekannt.')).toHaveCount(0);
});

for (const [name, code, text] of [
  ['refused', 1, /hat den Zugriff auf den Standort abgelehnt/],
  ['unavailable', 2, /konnte nicht ermittelt werden/],
] as const) {
  test(`a ${name} location is explained`, async ({ page }) => {
    await answerLocation(page, code);
    await page.goto('/settings');
    await toggle(page).click();
    await expect(page.getByText(text)).toBeVisible();
    await expect(toggle(page)).not.toBeChecked();
    await expectAccessible(page);
  });
}

test('account and suggestions only show the message and send no request', async ({ page }) => {
  for (const [path, names] of [
    ['/settings', ['Anmelden oder registrieren']],
    ['/suggest', ['Ort hinzufügen', 'Meine Vorschläge']],
  ] as const) {
    await page.goto(path);
    await expect(page.getByRole('heading', { level: 1 })).toBeVisible();
    await page.waitForLoadState('networkidle');
    const requests: string[] = [];
    const record = (request: { url: () => string }) => requests.push(request.url());
    page.on('request', record);
    for (const name of names) {
      await page.getByRole('button', { name }).click();
      await expect(page.getByText('Wird in künftigen Versionen unterstützt')).toBeVisible();
      await page.keyboard.press('Escape');
      await expect(page.getByText('Wird in künftigen Versionen unterstützt')).toBeHidden();
    }
    expect(requests).toEqual([]);
    page.off('request', record);
  }
});

test('the data sources link every dataset, licence and map service', async ({ page }) => {
  await page.goto('/data-sources');
  for (const [name, href] of [
    ['Öffentliche Toiletten', /offentliche-toiletten-wfs/],
    ['Trinkwasserbrunnen', /trinkwasserbrunnen-wfs/],
    ['Kühle Räume (Hitzeschutz)', /kuhle-raume-hitzeschutz-wfs/],
    ['basemap.de Web Vektor', /basemap\.de/],
    ['OpenFreeMap', /openfreemap\.org/],
    ['CC BY 4.0', /creativecommons\.org/],
  ] as const) {
    await expect(page.getByRole('link', { name })).toHaveAttribute('href', href);
  }
  await expect(page.getByRole('link', { name: 'DL-DE Zero 2.0' })).toHaveCount(3);
});

test('the legal page names the provider and has no placeholder', async ({ page }) => {
  await page.goto('/legal');
  await expect(page.getByRole('link', { name: 'bogdanyan auf GitHub' })).toHaveAttribute(
    'href',
    'https://github.com/bogdanyan',
  );
  await expect(page.getByRole('heading', { level: 3 })).toHaveCount(7);
  await expect(page.getByText(/PLATZHALTER/)).toHaveCount(0);
});

test('the version shows once, on a phone and on a desktop', async ({ page }) => {
  await page.goto('/settings');
  await expect(page.getByText('Version dev').filter({ visible: true })).toHaveCount(1);
});

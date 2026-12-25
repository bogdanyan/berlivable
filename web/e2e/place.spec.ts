import type { Page } from '@playwright/test';
import fountain from '../src/test/fixtures/detail-fountain.json' with { type: 'json' };
import toilet from '../src/test/fixtures/detail-toilet.json' with { type: 'json' };
import { expect, expectAccessible, test } from './fixtures';

const heading = (page: Page) => page.getByRole('heading', { level: 1 });
const answer = (page: Page, json: object) =>
  page.route(/\/api\/v1\/utilities\/\d+$/, (route) => route.fulfill({ json }));

test('the content comes in the documented order', async ({ page }) => {
  await answer(page, { ...toilet, images_urls: ['/favicon.png'] });
  await page.goto('/places/268');
  await expect(heading(page)).toHaveText(toilet.name);
  const content = await page.getByRole('main').innerText();
  const order = [
    toilet.name,
    'Berliner Toilette',
    toilet.address,
    'Aktualisiert',
    'Stufenlos',
    'Route',
    'Auf der Karte',
    'Wickeltisch',
    'Ganzjährig',
    '08:00 – 20:00',
    'Kostenlos',
    'Änderung vorschlagen',
    'Entfernung vorschlagen',
    'BEWERTUNG',
    'FOTOS',
    'QUELLE',
    toilet.source.name,
  ].map((text) => content.toLowerCase().indexOf(text.toLowerCase()));
  expect(order).not.toContain(-1);
  expect(order).toEqual(order.toSorted((a, b) => a - b));
});

test('the open state follows the selected time', async ({ page }) => {
  await answer(page, fountain);
  await page.goto('/places/512?at=2027-07-15T14:00');
  await expect(page.getByText('Geöffnet am 15.07.2027, 14:00')).toBeVisible();
  await page.goto('/places/512?at=2027-02-15T14:00');
  await expect(page.getByText('Geschlossen am 15.02.2027, 14:00')).toBeVisible();
  await expect(page.getByText('Mai – Oktober (außerhalb der Saison)')).toBeVisible();
});

test('now is read on the clock of Berlin', async ({ page }) => {
  // 18:30 UTC is 20:30 in Berlin, half an hour after closing.
  await page.clock.setFixedTime('2027-07-15T18:30:00Z');
  await page.goto('/places/268');
  await expect(page.getByText('Geschlossen', { exact: true })).toBeVisible();
  await page.clock.setFixedTime('2027-07-15T17:30:00Z');
  await page.reload();
  await expect(page.getByText('Jetzt geöffnet')).toBeVisible();
});

test('unsupported controls only show the message and send no request', async ({ page }) => {
  await page.goto('/places/268');
  await expect(heading(page)).toHaveText(toilet.name);
  await page.waitForLoadState('networkidle');
  const requests: string[] = [];
  page.on('request', (request) => requests.push(request.url()));
  for (const name of [
    'Änderung vorschlagen',
    'Entfernung vorschlagen',
    'Daumen hoch: 0',
    'Daumen runter: 0',
  ]) {
    await page.getByRole('button', { name }).click();
    const message = page.getByText('Wird in künftigen Versionen unterstützt');
    await expect(message).toBeVisible();
    await page.getByRole('button', { name: 'Hinweis schließen' }).click();
    await expect(message).toBeHidden();
  }
  expect(requests).toEqual([]);
});

test('View on map carries the filters and the place', async ({ page }) => {
  await page.goto('/places/268?tags=toilet&at=2027-07-15T14:00');
  await page.getByRole('link', { name: 'Auf der Karte' }).click();
  await expect(page).toHaveURL(/\/map\?/);
  expect(Object.fromEntries(new URL(page.url()).searchParams)).toMatchObject({
    tags: 'toilet',
    at: '2027-07-15T14:00',
    place: '268',
  });
});

test('an invalid id sends no request for a place', async ({ page }) => {
  const requests: string[] = [];
  page.on('request', (request) => {
    if (request.url().includes('/api/v1/utilities/')) requests.push(request.url());
  });
  await page.goto('/places/abc?tags=toilet');
  await expect(heading(page)).toHaveText('Ort nicht gefunden');
  await expectAccessible(page);
  expect(requests).toEqual([]);
  await page.getByRole('link', { name: 'Zur Startseite' }).click();
  await expect(page).toHaveURL('/?tags=toilet');
});

test('a failure is named and can be retried', async ({ page }) => {
  let failing = true;
  await page.route(/\/api\/v1\/utilities\/\d+$/, (route) =>
    failing ? route.abort() : route.fulfill({ json: toilet }),
  );
  await page.goto('/places/268');
  await expect(page.getByRole('alert')).toContainText('konnte nicht geladen werden', {
    timeout: 10_000,
  });
  failing = false;
  await page.getByRole('button', { name: 'Erneut versuchen' }).click();
  await expect(heading(page)).toHaveText(toilet.name);
});

test('the distance needs a location', async ({ page, context }) => {
  await context.grantPermissions(['geolocation']);
  await context.setGeolocation({ latitude: 52.52, longitude: 13.405 });
  await page.goto('/places/268');
  await expect(heading(page)).toHaveText(toilet.name);
  await expect(page.getByText('3,4 km')).toHaveCount(0);
  await page.evaluate(() => localStorage.setItem('location', 'on'));
  await page.reload();
  await expect(page.getByText('3,4 km')).toBeVisible();
});

test('the page fits a narrow screen with large text', async ({ page }) => {
  await page.setViewportSize({ width: 320, height: 700 });
  await page.goto('/places/268');
  await expect(heading(page)).toHaveText(toilet.name);
  await page.addStyleTag({ content: 'html { font-size: 200% }' });
  expect(
    await page.evaluate(() => document.documentElement.scrollWidth - window.innerWidth),
  ).toBeLessThanOrEqual(0);
});

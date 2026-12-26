import type { Page } from '@playwright/test';
import searchFixture from '../src/test/fixtures/search.json' with { type: 'json' };
import { expect, expectAccessible, test } from './fixtures';

interface Search {
  at?: string;
  sort?: { field: string };
  user_location?: unknown;
  attribute_filters: { tags?: string[]; is_open_now?: boolean };
  pagination: { limit: number; offset: number };
}

/** Answers like the API: `count` places for a request, or an error for a status from 400. */
async function mockSearch(page: Page, count: (search: Search) => number) {
  const requests: Search[] = [];
  await page.route('**/utilities/search', (route) => {
    const search = route.request().postDataJSON() as Search;
    requests.push(search);
    const total = count(search);
    if (total >= 400) return route.fulfill({ status: total, json: {} });
    const { limit, offset } = search.pagination;
    const features = Array.from(
      { length: Math.max(0, Math.min(limit, total - offset)) },
      (_, i) => {
        const sample = searchFixture.features[(offset + i) % searchFixture.features.length];
        return {
          ...sample,
          id: offset + i + 1,
          properties: {
            ...sample?.properties,
            name: `Ort ${offset + i + 1}`,
            distance_meters: search.user_location ? 100 + i : null,
          },
        };
      },
    );
    return route.fulfill({
      json: { type: 'FeatureCollection', features, total, limit, offset },
    });
  });
  return requests;
}

const status = (page: Page) =>
  page.getByRole('region', { name: 'Orte' }).getByRole('status').first();
const params = (page: Page) => Object.fromEntries(new URL(page.url()).searchParams);

test.use({ timezoneId: 'America/New_York' });

test('the list filters, pages and keeps its state after a reload', async ({ page }) => {
  await mockSearch(page, ({ attribute_filters }) => (attribute_filters.tags ? 60 : 120));
  await page.goto('/');
  await expect(status(page)).toHaveText('120 Orte');
  await page.getByRole('button', { name: 'Toilette finden' }).click();
  await expect(status(page)).toHaveText('60 Orte');
  await page.getByRole('button', { name: 'Mehr anzeigen' }).click();
  await expect(page.getByRole('link', { name: /^Ort 60 / })).toBeVisible();
  await expect(page.getByRole('button', { name: 'Mehr anzeigen' })).toHaveCount(0);

  await page.goto('/?tags=toilet&flags=accessible&sort=rating&at=2027-07-15T14:00');
  const before = params(page);
  await page.reload();
  await expect(page.getByRole('button', { name: 'Toilette finden' })).toHaveAttribute(
    'aria-pressed',
    'true',
  );
  await expect(page.getByRole('button', { name: 'Zeitpunkt: 15.07.2027, 14:00' })).toBeVisible();
  await expect(page.getByRole('link', { name: 'Filter: 1 aktiv' })).toBeVisible();
  expect(params(page)).toEqual(before);
});

test('with a location the list sorts by distance or rating', async ({ page, context }) => {
  await context.grantPermissions(['geolocation']);
  await context.setGeolocation({ latitude: 52.52, longitude: 13.405 });
  const requests = await mockSearch(page, () => 5);
  await page.goto('/');
  await expect(status(page)).toHaveText('5 Orte');
  expect(requests.some((request) => request.user_location)).toBe(false);
  await page.getByRole('button', { name: 'Standort nutzen' }).click();
  await expect(page.getByRole('link', { name: /^Ort 1 100 m/ })).toBeVisible();
  const sort = page.getByRole('combobox', { name: 'Sortierung' });
  await expect(sort).toHaveValue('distance');
  await sort.selectOption('rating');
  await expect(page).toHaveURL('/?sort=rating');
  await expect.poll(() => requests.at(-1)?.sort?.field).toBe('LIKES');
  await expect(page.getByRole('link', { name: /^Ort 1 100 m/ })).toBeVisible();
});

test('refusing the location leaves the page usable', async ({ page }) => {
  await page.addInitScript(() => {
    navigator.geolocation.watchPosition = (_, fail) => {
      fail?.({ code: 1, PERMISSION_DENIED: 1 } as GeolocationPositionError);
      return 0;
    };
  });
  await mockSearch(page, () => 5);
  await page.goto('/');
  await page.getByRole('button', { name: 'Standort nutzen' }).click();
  await expect(page.getByText(/gibt den Standort nicht frei/)).toBeVisible();
  await expect(page.getByRole('combobox', { name: 'Sortierung' })).toHaveValue('rating');
  await page.getByRole('button', { name: 'Toilette finden' }).click();
  await expect(page).toHaveURL('/?tags=toilet');
  await expect(status(page)).toHaveText('5 Orte');
  await expectAccessible(page);
});

for (const colorScheme of ['light', 'dark'] as const) {
  test(`a season that hides places leads to a summer day (${colorScheme})`, async ({ page }) => {
    await page.emulateMedia({ colorScheme });
    await page.clock.setFixedTime(new Date('2026-12-25T23:30:00Z'));
    await mockSearch(page, ({ at, attribute_filters }) =>
      !attribute_filters.is_open_now || at?.includes('-07-') ? 20 : 0,
    );
    await page.goto('/?tags=drinking_water');
    await expect(page.getByText(/20 passende Orte sind .* außerhalb ihrer Saison/)).toBeVisible();
    await expect(page.getByText('Kein Ort passt zu: Trinkwasser, Jetzt geöffnet')).toBeVisible();
    await expectAccessible(page);

    await page.getByRole('button', { name: 'Datum wählen' }).click();
    const dialog = page.getByRole('dialog', { name: 'Datum und Uhrzeit' });
    // Already the next day in Berlin, but not where this browser is.
    await expect(dialog.getByLabel('Datum')).toHaveValue('2026-12-26');
    await expect(dialog.getByLabel('Uhrzeit')).toHaveValue('00:30');
    await expectAccessible(page);
    await dialog.getByRole('button', { name: /Sommertag/ }).click();
    await expect(dialog).toHaveCount(0);
    expect(params(page)).toEqual({ tags: 'drinking_water', at: '2027-07-15T14:00' });
    await expect(status(page)).toHaveText('20 Orte');
    await expect(page.getByText(/Donnerstag, 15. Juli 2027/)).toBeVisible();
    await expectAccessible(page);
  });
}

test('the picker works by keyboard and gives the focus back', async ({ page }) => {
  await page.goto('/');
  const control = page.getByRole('button', { name: 'Zeitpunkt: jetzt' });
  await control.focus();
  await page.keyboard.press('Enter');
  const dialog = page.getByRole('dialog');
  await expect(dialog).toBeVisible();
  await page.keyboard.press('Escape');
  await expect(dialog).toHaveCount(0);
  await expect(control).toBeFocused();

  await page.keyboard.press('Enter');
  await dialog.getByLabel('Datum').fill('');
  await dialog.getByLabel('Uhrzeit').press('Enter');
  await expect(dialog.getByLabel('Datum')).toBeFocused();
  await expect(dialog.getByText(/vollständiges Datum/)).toBeVisible();
  await expectAccessible(page);
  await dialog.getByLabel('Datum').fill('2027-08-02');
  await dialog.getByLabel('Uhrzeit').fill('09:30');
  await dialog.getByLabel('Uhrzeit').press('Enter');
  await expect(page).toHaveURL(/at=2027-08-02T09%3A30/);

  await page.getByRole('button', { name: 'Zurück zu jetzt' }).click();
  await expect(page).toHaveURL('/');
  await expect(control).toBeFocused();
});

test('Filters applies a draft once, to the page it was opened from', async ({ page }) => {
  await page.goto('/settings?tags=toilet');
  await page.getByRole('link', { name: 'Start' }).click();
  await page.getByRole('link', { name: 'Filter: 1 aktiv' }).click();
  await page.getByText('Rollstuhlgerecht').click();
  expect(params(page)).toEqual({ tags: 'toilet' });
  await page.getByRole('link', { name: 'Zurück' }).click();
  await expect(page).toHaveURL('/?tags=toilet');

  await page.getByRole('link', { name: 'Filter: 1 aktiv' }).click();
  await expect(page.getByRole('switch', { name: 'Rollstuhlgerecht' })).not.toBeChecked();
  await page.getByText('Rollstuhlgerecht').click();
  await page.getByRole('button', { name: 'Anwenden' }).click();
  await expect(page).toHaveURL('/?tags=toilet&flags=openNow%2Caccessible');
  await expect(page.getByRole('link', { name: 'Filter: 2 aktiv' })).toBeVisible();
  // One step back is the page before Home: Apply left no extra entry.
  await page.goBack();
  await expect(page).toHaveURL('/settings?tags=toilet');
});

test('errors are named, also above older results', async ({ page }) => {
  let broken = true;
  await mockSearch(page, ({ pagination }) => (broken || pagination.offset > 0 ? 429 : 60));
  await page.goto('/');
  await expect(page.getByRole('alert')).toContainText('Zu viele Anfragen');
  broken = false;
  await page.getByRole('button', { name: 'Erneut versuchen' }).click();
  await expect(status(page)).toHaveText('60 Orte');
  await page.getByRole('button', { name: 'Mehr anzeigen' }).click();
  await expect(page.getByRole('alert')).toHaveText(/Weitere Orte konnten nicht geladen werden/);
  await expect(page.getByRole('link', { name: /^Ort 1 / })).toBeVisible();
  await expectAccessible(page);
});

test('a double click on Apply goes back only once', async ({ page }) => {
  await page.goto('/settings');
  await page.getByRole('link', { name: 'Start', exact: true }).click();
  await page.getByRole('link', { name: /^Filter/ }).click();
  await page.getByRole('switch', { name: 'Jetzt geöffnet' }).click();
  await page.getByRole('button', { name: 'Anwenden' }).dblclick();
  await expect(page).toHaveURL('/?flags=');
  await expect(page.getByRole('heading', { level: 1 })).toHaveText('Orte in der Nähe');
});

test('a link with an impossible year opens the current places', async ({ page }) => {
  await page.goto('/?at=0202-01-15T14:00');
  await expect(page.getByRole('heading', { level: 1 })).toHaveText('Orte in der Nähe');
  await expect(page.getByRole('button', { name: 'Zeitpunkt: jetzt' })).toBeVisible();
});

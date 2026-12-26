import type { Page, Route } from '@playwright/test';
import { expect, expectAccessible, test } from './fixtures';

type Bbox = [number, number, number, number];
interface Body {
  spatial_filter?: { bbox: Bbox };
  attribute_filters?: { is_open_now?: boolean; tags?: string[] };
  pagination?: { limit: number };
}

/** The middle of the opening view, in the projection of the map. */
const CENTER = [13.425, 52.5079] as const;
const PLACE = {
  type: 'Feature',
  id: 7,
  geometry: { type: 'Point', coordinates: CENTER },
  properties: {
    name: 'Trinkbrunnen Mitte',
    tags: ['drinking_water'],
    likes: 0,
    dislikes: 0,
    updated_at: '2026-12-25T12:00:00Z',
    is_open_now: true,
    distance_meters: null,
    user_vote: null,
  },
};
const LIGHT = 'https://sgx.geodatenzentrum.de/gdz_basemapde_vektor/styles/bm_web_col.json';
const DARK = 'https://basemap.de/data/produkte/web_vektor/styles/bm_web_drk.json';
const FALLBACK = 'https://tiles.openfreemap.org/styles/liberty';

/** Base maps in one colour each, with a tile source, so that no request leaves the machine. */
const style = (color: string) => ({
  version: 8,
  sources: { base: { type: 'vector', tiles: ['https://tiles.invalid/{z}/{x}/{y}.pbf'] } },
  layers: [
    { id: 'land', type: 'background', paint: { 'background-color': color } },
    { id: 'road', type: 'line', source: 'base', 'source-layer': 'road' },
  ],
});

interface Mock {
  /** Bodies of the searches the map sent, by endpoint. */
  counts: Body[];
  places: Body[];
  styles: string[];
  fail: boolean;
  total: number;
  features: unknown[];
}

async function mock(page: Page, blocked: string[] = []): Promise<Mock> {
  const state: Mock = {
    counts: [],
    places: [],
    styles: [],
    fail: false,
    total: 1,
    features: [PLACE],
  };
  await page.route(/^https:\/\//, (route) => {
    const url = route.request().url();
    if (url.startsWith('https://tiles.invalid/')) return route.fulfill({ status: 200, body: '' });
    if (blocked.includes(url)) return route.abort();
    const color = { [LIGHT]: '#ffffff', [DARK]: '#000000', [FALLBACK]: '#ffff00' }[url];
    if (!color) return route.abort();
    state.styles.push(url);
    return route.fulfill({ json: style(color) });
  });
  await page.route('**/api/v1/utilities/search', (route) => {
    const body = route.request().postDataJSON() as Body;
    // The list beside the map gets its answer from the fixtures.
    if (body.pagination?.limit === 50) return route.fallback();
    if (body.spatial_filter) state.places.push(body);
    if (state.fail) return route.fulfill({ status: 500, json: {} });
    const { features, total } = state;
    return route.fulfill({
      json: { type: 'FeatureCollection', features, total, limit: 2000, offset: 0 },
    });
  });
  await page.route('**/api/v1/utilities/search/clusters', (route) => {
    state.counts.push(route.request().postDataJSON() as Body);
    if (state.fail) return route.fulfill({ status: 500, json: {} });
    return route.fulfill({
      json: {
        cells: [{ count: 37, centroid: CENTER, bbox: [13.41, 52.5, 13.44, 52.516] }],
        total: 37,
      },
    });
  });
  await page.route('**/api/v1/utilities/7', (route) =>
    route.fulfill({ json: { id: 7, name: PLACE.properties.name, coordinates: CENTER } }),
  );
  return state;
}

const canvas = (page: Page) => page.getByRole('region', { name: /^Karte\./ });
const status = (page: Page) => page.getByRole('main').getByText(/^Orte in diesem Ausschnitt/);
const preview = (page: Page) => page.getByRole('group', { name: 'Ausgewählter Ort' });
const card = (page: Page) => preview(page).getByRole('link', { name: /Trinkbrunnen Mitte/ });

/** Clicks what is drawn at the middle of the map. A pin stands above its place. */
async function clickMiddle(page: Page, above = 0) {
  const box = await canvas(page).boundingBox();
  if (!box) throw new Error('No map');
  await page.mouse.click(box.x + box.width / 2, box.y + box.height / 2 - above);
}

async function drag(page: Page, dx: number) {
  const box = await canvas(page).boundingBox();
  if (!box) throw new Error('No map');
  const x = box.x + box.width / 2;
  const y = box.y + box.height * 0.4;
  await page.mouse.move(x, y);
  await page.mouse.down();
  await page.mouse.move(x + dx / 2, y, { steps: 4 });
  await page.mouse.move(x + dx, y, { steps: 4 });
  // Without a rest the map would glide on.
  await page.waitForTimeout(200);
  await page.mouse.up();
}

/** The colour of the map between the symbols, from a screenshot decoded by the browser. */
const background = async (page: Page) => {
  const box = await canvas(page).boundingBox();
  if (!box) throw new Error('No map');
  const clip = { x: box.x + 10, y: box.y + box.height * 0.6, width: 4, height: 4 };
  const shot = (await page.screenshot({ clip })).toString('base64');
  return page.evaluate(async (data) => {
    const image = new Image();
    image.src = `data:image/png;base64,${data}`;
    await image.decode();
    const context = document.createElement('canvas').getContext('2d');
    context?.drawImage(image, 0, 0);
    return [...(context?.getImageData(1, 1, 1, 1).data ?? [])].slice(0, 3).join();
  }, shot);
};

test('opens on the city with counts; a tap on a bubble leads to the places', async ({ page }) => {
  const api = await mock(page);
  await page.goto('/map');
  await expect(status(page)).toHaveText('Orte in diesem Ausschnitt: ungefähr 37');
  expect(api.places).toHaveLength(0);
  expect(api.counts[0]?.attribute_filters).toEqual({ is_open_now: true });

  await expect(async () => {
    await clickMiddle(page);
    await expect(status(page)).toHaveText('Orte in diesem Ausschnitt: 1', { timeout: 1500 });
  }).toPass();
  const [west = 0, , east = 0] = api.places.at(-1)?.spatial_filter?.bbox ?? [];
  expect(east - west).toBeLessThan(0.3);
});

test('a tap on a pin shows its preview, which keeps the filters', async ({ page }) => {
  await mock(page);
  // Opens on place 7, then closes it, which leaves its pin in the middle.
  await page.goto('/map?tags=drinking_water&place=7');
  await expect(card(page)).toBeVisible();
  await page.getByRole('button', { name: 'Vorschau schließen' }).click();
  await expect(page).toHaveURL('/map?tags=drinking_water');
  await expect(preview(page)).toBeHidden();
  await expect(canvas(page)).toBeFocused();

  await expect(async () => {
    await clickMiddle(page, 18);
    await expect(card(page)).toBeVisible({ timeout: 1500 });
  }).toPass();
  await expect(page).toHaveURL('/map?tags=drinking_water&place=7');
  await expect(card(page)).toHaveAttribute('href', '/places/7?tags=drinking_water');

  // A tap beside every pin closes the preview.
  await clickMiddle(page, 120);
  await expect(preview(page)).toBeHidden();
});

test('a pan asks again only outside the area it knows', async ({ page }) => {
  const api = await mock(page);
  await page.goto('/map?place=7');
  await expect(card(page)).toBeVisible();
  const large = () =>
    api.places.filter(
      ({ spatial_filter: where }) => where && where.bbox[2] - where.bbox[0] > 0.001,
    );
  await expect.poll(() => large().length).toBeGreaterThan(0);
  await expect(status(page)).toHaveText('Orte in diesem Ausschnitt: 1');
  const before = large().length;
  await drag(page, 40);
  await page.waitForTimeout(300);
  expect(large()).toHaveLength(before);
  await drag(page, -180);
  await drag(page, -180);
  await expect.poll(() => large().length).toBeGreaterThan(before);
});

test('zooming out changes from places to counts', async ({ page }) => {
  const api = await mock(page);
  await page.goto('/map?place=7');
  await expect(card(page)).toBeVisible();
  await expect(status(page)).toHaveText('Orte in diesem Ausschnitt: 1');
  const before = api.counts.length;
  await expect(async () => {
    await page.getByRole('button', { name: 'Verkleinern' }).click();
    await expect(status(page)).toHaveText(/ungefähr 37/, { timeout: 600 });
  }).toPass();
  expect(api.counts.length).toBeGreaterThan(before);
  await page.getByRole('button', { name: 'Vergrößern' }).click();
  await expect(preview(page)).toBeVisible();
});

test('a theme switch changes the base map and keeps the places', async ({ page }) => {
  const api = await mock(page);
  await page.emulateMedia({ colorScheme: 'light' });
  await page.goto('/map?place=7');
  await expect(card(page)).toBeVisible();
  await expect.poll(() => background(page)).toBe('255,255,255');
  await page.emulateMedia({ colorScheme: 'dark' });
  await expect.poll(() => background(page)).toBe('0,0,0');
  expect(new Set(api.styles)).toEqual(new Set([LIGHT, DARK]));

  await page.getByRole('button', { name: 'Vorschau schließen' }).click();
  await expect(async () => {
    await clickMiddle(page, 18);
    await expect(card(page)).toBeVisible({ timeout: 1500 });
  }).toPass();
});

test('the credit follows the base map, also when the fallback is used', async ({ page }) => {
  await mock(page);
  await page.goto('/map');
  await expect(page.getByText(/© GeoBasis-DE \/ BKG \(\d{4}\) CC BY 4.0/)).toBeVisible();
  await expect(page.getByRole('link', { name: 'CC BY 4.0' })).toBeVisible();

  await page.unrouteAll({ behavior: 'ignoreErrors' });
  await mock(page, [LIGHT]);
  await page.reload();
  await expect(page.getByText(/OpenFreeMap © OpenMapTiles, Daten von OpenStreetMap/)).toBeVisible();
  await expect(page.getByText(/GeoBasis/)).toBeHidden();
});

test('without any base map the places still work', async ({ page }) => {
  await mock(page, [LIGHT, FALLBACK]);
  await page.goto('/map');
  await expect(page.getByText(/Kartenhintergrund konnte nicht geladen werden/)).toBeVisible();
  await expect(async () => {
    await clickMiddle(page);
    await expect(status(page)).toHaveText('Orte in diesem Ausschnitt: 1', { timeout: 1500 });
  }).toPass();
});

test('a failed search is named and can be repeated', async ({ page }) => {
  const api = await mock(page);
  api.fail = true;
  await page.goto('/map');
  await expect(page.getByRole('alert')).toContainText('konnten nicht aktualisiert werden', {
    timeout: 10_000,
  });
  api.fail = false;
  await page.getByRole('button', { name: 'Erneut versuchen' }).click();
  await expect(status(page)).toHaveText(/37/);
  await expect(page.getByRole('alert')).toBeHidden();
});

test('names the filters when nothing is in view, and the limit when it is hit', async ({
  page,
}) => {
  const api = await mock(page);
  await page.goto('/map?place=7');
  await expect(card(page)).toBeVisible();
  api.features = [];
  api.total = 0;
  await page.getByRole('button', { name: 'Toilette', exact: true }).click();
  await expect(
    page.getByText('Keine Orte in diesem Ausschnitt für: Toilette, Jetzt geöffnet.'),
  ).toBeVisible();
  await expect(page.getByText('Noch keine offenen Daten')).toBeVisible();

  api.features = [PLACE];
  api.total = 2001;
  await page.getByRole('button', { name: 'Filter entfernen' }).click();
  await expect(page).toHaveURL('/map?place=7&flags=');
  await expect(page.getByText(/daher sind die Zahlen ungefähr/)).toBeVisible();
});

test('"View on map" on a place page leads to the place', async ({ page }) => {
  const api = await mock(page);
  await page.goto('/places/268');
  await page.getByRole('link', { name: 'Auf der Karte' }).click();
  await expect(page).toHaveURL('/map?place=268');
  await expect
    .poll(() => {
      const [west = 0, , east = 180] = api.places.at(-1)?.spatial_filter?.bbox ?? [];
      return east - west;
    })
    .toBeLessThan(0.1);
  expect(api.counts).toHaveLength(0);
});

test('works by keyboard', async ({ page }) => {
  await mock(page);
  await page.goto('/map?place=7');
  await expect(card(page)).toBeVisible();
  await expect(status(page)).toHaveText('Orte in diesem Ausschnitt: 1');
  await canvas(page).focus();
  await page.keyboard.press('Escape');
  await expect(preview(page)).toBeHidden();
  await expect(async () => {
    await canvas(page).focus();
    await page.keyboard.press('Enter');
    await expect(card(page)).toBeFocused({ timeout: 1500 });
  }).toPass();
});

test('asks for the location only after a click', async ({ page, context }) => {
  await context.grantPermissions(['geolocation']);
  await context.setGeolocation({ latitude: 52.45, longitude: 13.3 });
  await page.addInitScript(() => {
    const original = navigator.geolocation.watchPosition.bind(navigator.geolocation);
    navigator.geolocation.watchPosition = (...args) => {
      document.documentElement.dataset.asked = 'yes';
      return original(...args);
    };
  });
  const api = await mock(page);
  await page.goto('/map');
  await expect(status(page)).toHaveText(/37/);
  await expect(page.locator('html')).not.toHaveAttribute('data-asked');
  await page.getByRole('button', { name: 'Meinen Standort zeigen' }).click();
  await expect
    .poll(() => {
      const [west = 0, south = 0, east = 0, north = 0] =
        api.places.at(-1)?.spatial_filter?.bbox ?? [];
      return west < 13.3 && east > 13.3 && south < 52.45 && north > 52.45;
    })
    .toBe(true);
});

test('says when the location is only approximate', async ({ page, context }) => {
  await context.grantPermissions(['geolocation']);
  await context.setGeolocation({ latitude: 52.46, longitude: 13.33, accuracy: 3000 });
  await mock(page);
  await page.goto('/map');
  await page.getByRole('button', { name: 'Meinen Standort zeigen' }).click();
  await expect(page.getByText(/Standort ist nur ungefähr bekannt/)).toBeVisible({
    timeout: 10_000,
  });
});

test('the locate button moves at once, but not after the map was dragged', async ({ page }) => {
  const api = await mock(page);
  await page.addInitScript(() => {
    navigator.geolocation.watchPosition = (done) => {
      done({
        coords: { latitude: 52.45, longitude: 13.3, accuracy: 80 },
      } as GeolocationPosition);
      return 1;
    };
  });
  const middle = () => {
    const [west = 0, , east = 0] = api.places.at(-1)?.spatial_filter?.bbox ?? [];
    return (west + east) / 2;
  };
  await page.goto('/map');
  await expect(status(page)).toHaveText(/37/);
  const button = page.getByRole('button', { name: 'Meinen Standort zeigen' });
  await button.click();
  await expect.poll(middle, { timeout: 4000 }).toBeCloseTo(13.3, 2);
  await expect(button).toHaveAttribute('aria-busy', 'true');
  const box = await canvas(page).boundingBox();
  if (!box) throw new Error('The map has no size');
  const y = box.y + box.height / 2;
  for (let i = 0; i < 2; i++) {
    await page.mouse.move(box.x + box.width * 0.7, y);
    await page.mouse.down();
    await page.mouse.move(box.x + box.width * 0.1, y, { steps: 5 });
    await page.mouse.up();
  }
  await expect.poll(middle).toBeGreaterThan(13.31);
  await expect(button).not.toHaveAttribute('aria-busy', 'true', { timeout: 8000 });
  await page.waitForTimeout(1000);
  expect(middle()).toBeGreaterThan(13.31);
});

test('says when the location is blocked', async ({ page }) => {
  await mock(page);
  await page.addInitScript(() => {
    navigator.geolocation.watchPosition = (_, refuse) => {
      refuse?.({ code: 1, PERMISSION_DENIED: 1 } as GeolocationPositionError);
      return 0;
    };
  });
  await page.goto('/map');
  await page.getByRole('button', { name: 'Meinen Standort zeigen' }).click();
  await expect(page.getByText(/Der Browser blockiert den Standort/)).toBeVisible();
  await expect(status(page)).toHaveText(/37/);
});

for (const width of [320, 390]) {
  for (const base of ['main', 'fallback']) {
    test(`a message does not cover the credit (${width} px, ${base})`, async ({ page }) => {
      await mock(page, base === 'main' ? [] : [LIGHT]);
      await page.setViewportSize({ width, height: 844 });
      await page.addInitScript(() => {
        navigator.geolocation.watchPosition = (_done, failed) => {
          failed?.({ code: 1, PERMISSION_DENIED: 1 } as GeolocationPositionError);
          return 0;
        };
      });
      await page.goto('/map');
      const credit = page.locator('p').filter({
        has: page.getByRole('link', { name: base === 'main' ? 'BKG' : 'OpenFreeMap' }),
      });
      await expect(credit).toBeVisible();
      await page.getByRole('button', { name: 'Meinen Standort zeigen' }).click();
      const message = page.getByRole('status').filter({ hasText: 'Der Browser blockiert' });
      await expect(message).toBeVisible();
      const top = await credit.evaluate((element) => element.getBoundingClientRect().top);
      const bottom = await message.evaluate(
        (element) => element.parentElement?.getBoundingClientRect().bottom,
      );
      expect(bottom).toBeLessThanOrEqual(top);
    });
  }
}

test('Back returns to the same view and preview', async ({ page }) => {
  const api = await mock(page);
  await page.goto('/map?place=7');
  await expect(card(page)).toBeVisible();
  const width = () => {
    const { bbox } = api.places.findLast(
      ({ spatial_filter: where }) => where && where.bbox[2] - where.bbox[0] > 0.001,
    )?.spatial_filter ?? { bbox: [0, 0, 0, 0] };
    return bbox[2] - bbox[0];
  };
  await expect.poll(width).toBeGreaterThan(0);
  const opened = width();
  await page.getByRole('button', { name: 'Verkleinern' }).click();
  await expect.poll(width).toBeGreaterThan(opened * 1.9);
  const before = width();
  await card(page).click();
  await expect(page).toHaveURL(/\/places\/7/);
  await page.goBack();
  await expect(card(page)).toBeVisible();
  expect(width()).toBe(before);
});

for (const width of [390, 1440]) {
  test(`fits the screen and is accessible (${width} px)`, async ({ page }) => {
    await mock(page);
    await page.setViewportSize({ width, height: 844 });
    await page.goto('/map?place=7');
    await expect(card(page)).toBeVisible();
    await expect(page.getByRole('region', { name: 'Liste der Orte' })).toHaveCount(
      width >= 1024 ? 1 : 0,
    );
    const overflow = await page.evaluate(() => [
      document.documentElement.scrollWidth - window.innerWidth,
      document.documentElement.scrollHeight - window.innerHeight,
    ]);
    expect(overflow[0]).toBeLessThanOrEqual(0);
    expect(overflow[1]).toBeLessThanOrEqual(0);
    await expectAccessible(page);
  });
}

for (const width of [360, 390, 440]) {
  test(`all tags fit above the map, and the time takes only the room it needs (${width} px)`, async ({
    page,
  }) => {
    await mock(page);
    await page.setViewportSize({ width, height: 800 });
    await page.goto('/map');
    const tags = page.getByRole('main').getByRole('group').first();
    await expect(tags.getByRole('button')).toHaveCount(7);
    const last = await tags.getByRole('button').last().boundingBox();
    expect((last?.x ?? width) + (last?.width ?? 0)).toBeLessThanOrEqual(width);
    const time = await page.getByRole('button', { name: 'Zeitpunkt: jetzt' }).boundingBox();
    expect(time?.width).toBeLessThan(180);
  });
}

test('Escape in the date picker or the list leaves the selected place alone', async ({ page }) => {
  await mock(page);
  await page.setViewportSize({ width: 1440, height: 900 });
  await page.goto('/map?place=7');
  await expect(card(page)).toBeVisible();
  await page.getByRole('button', { name: 'Zeitpunkt: jetzt' }).click();
  await expect(page.getByRole('dialog')).toBeVisible();
  await page.keyboard.press('Escape');
  await expect(page.getByRole('dialog')).toBeHidden();
  await expect(card(page)).toBeVisible();

  await page.getByRole('region', { name: 'Liste der Orte' }).getByRole('link').first().focus();
  await page.keyboard.press('Escape');
  await expect(card(page)).toBeVisible();
  await expect(page).toHaveURL('/map?place=7');

  await canvas(page).focus();
  await page.keyboard.press('Escape');
  await expect(preview(page)).toBeHidden();
});

test('the preview of a place names a lost connection and can be repeated', async ({
  page,
  context,
}) => {
  await mock(page);
  await page.goto('/map');
  await expect(status(page)).toHaveText(/37/);
  await context.setOffline(true);
  // Mocked answers would still arrive.
  const lost = (route: Route) => route.abort();
  await page.route('**/api/v1/utilities/7', lost);
  // As with Back and Forward: the address changes without a new page load.
  await page.evaluate(() => {
    history.pushState(null, '', '/map?place=7');
    dispatchEvent(new PopStateEvent('popstate'));
  });
  const retry = preview(page).getByRole('button', { name: 'Erneut versuchen' });
  await expect(retry).toBeVisible({ timeout: 10_000 });
  await context.setOffline(false);
  await page.unroute('**/api/v1/utilities/7', lost);
  await retry.click();
  await expect(card(page)).toBeVisible();
});

test('places hidden by "open now" are not all called closed', async ({ page }) => {
  await mock(page);
  await page.route('**/api/v1/utilities/search', (route) => {
    const open = (route.request().postDataJSON() as Body).attribute_filters?.is_open_now;
    const features = open ? [] : [PLACE];
    return route.fulfill({ json: { features, total: features.length, limit: 2000, offset: 0 } });
  });
  await page.goto('/map?place=7');
  await expect(page.getByText(/oder Öffnungszeiten unbekannt: 1\./)).toBeVisible();
  await page.getByRole('button', { name: 'Diese Orte auch zeigen' }).click();
  await expect(page).toHaveURL('/map?place=7&flags=');
});

import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { render, screen, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { createMemoryRouter, RouterProvider } from 'react-router';
import { afterEach, beforeEach, expect, test, vi } from 'vitest';
import type { PlaceDetail } from '../../api/client';
import { turnLocationOff, requestLocation } from '../../state/location';
import clusters from '../../test/fixtures/clusters.json';
import coolroom from '../../test/fixtures/detail-coolroom.json';
import toilet from '../../test/fixtures/detail-toilet.json';
import { distanceMeters } from './distance';
import { PlacePage } from './PlacePage';

const request = vi.fn<(url: string) => Promise<Response>>();

function show(path: string, place: Partial<PlaceDetail> | number = {}) {
  request.mockImplementation(async (url) => {
    if (url.endsWith('/clusters')) return Response.json(clusters);
    if (typeof place === 'number') {
      return Response.json({ error: { code: 'X', message: '' } }, { status: place });
    }
    return Response.json({ ...toilet, ...place });
  });
  vi.stubGlobal('fetch', request);
  const router = createMemoryRouter([{ path: '/places/:id', element: <PlacePage /> }], {
    initialEntries: [path],
  });
  render(
    <QueryClientProvider
      client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}
    >
      <RouterProvider router={router} />
    </QueryClientProvider>,
  );
}
const title = (name: string) => screen.findByRole('heading', { level: 1, name });

beforeEach(() => {
  request.mockReset();
});
afterEach(() => {
  turnLocationOff();
  vi.unstubAllGlobals();
});

test('shows the facts, the source and its licence, with dataset text marked as German', async () => {
  show('/places/268?at=2027-07-15T14:00');
  expect(await title(toilet.name)).toHaveAttribute('lang', 'de');
  expect(screen.getByText(toilet.address)).toHaveAttribute('lang', 'de');
  expect(screen.getByText(/^Open on Jul 15, 2027/)).toBeVisible();
  expect(screen.getByText('Step-free access')).toBeVisible();
  expect(screen.queryByText('Pets welcome')).toBeNull();
  const source = screen.getByRole('region', { name: 'Source' });
  expect(within(source).getByText(toilet.source.name)).toBeVisible();
  expect(within(source).getByRole('link', { name: /DL-DE Zero 2.0/ })).toBeVisible();
  expect(within(source).queryByText('Community')).toBeNull();
});

test('names the community as the source', async () => {
  show('/places/1', { source: null });
  await title(toilet.name);
  expect(screen.getByText('Community')).toBeVisible();
});

test('shows an attribution, an unknown licence and community edits', async () => {
  show('/places/1', {
    source: {
      key: 'other',
      name: 'Andere Quelle',
      licence: 'Eigene Lizenz',
      attribution: '© Andere',
      has_community_edits: true,
    },
  });
  await title(toilet.name);
  for (const text of ['Andere Quelle', 'Eigene Lizenz', '© Andere', /changed by the community/]) {
    expect(screen.getByText(text)).toBeVisible();
  }
});

test('tells closed out of season from unknown hours', async () => {
  show('/places/1?at=2027-02-15T14:00', { ...coolroom, schedule: [] });
  await title(coolroom.name);
  expect(screen.getByText(/^Closed on Feb 15, 2027/)).toBeVisible();
  expect(screen.getByText('June – August (out of season)')).toBeVisible();
});

test('says that the hours are unknown', async () => {
  show('/places/1', { schedule: [] });
  await title(toilet.name);
  expect(screen.getByText('Hours unknown')).toBeVisible();
});

test('the links carry the filters', async () => {
  show('/places/268?tags=toilet&at=2027-07-15T14:00');
  await title(toilet.name);
  const map = screen.getByRole('link', { name: 'View on map' }).getAttribute('href');
  const url = new URL(map ?? '', 'http://localhost');
  expect(url.pathname).toBe('/map');
  expect(Object.fromEntries(url.searchParams)).toEqual({
    tags: 'toilet',
    at: '2027-07-15T14:00',
    place: '268',
  });
  const directions = screen.getByRole('link', { name: /^Directions/ });
  expect(directions).toHaveAttribute('target', '_blank');
  expect(directions.getAttribute('href')).toContain('destination=52.4971952,13.4377055');
});

test('shows a distance only with a location', async () => {
  show('/places/268');
  await title(toilet.name);
  expect(screen.queryByText(/ (k?m)$/)).toBeNull();
  vi.stubGlobal('navigator', {
    geolocation: {
      clearWatch: () => {},
      watchPosition: (success: (value: unknown) => void) =>
        success({ coords: { latitude: 52.52, longitude: 13.405, accuracy: 10 } }),
    },
  });
  await requestLocation();
  expect(await screen.findByText('3.4 km')).toBeVisible();
});

test('the distance is the great-circle distance', () => {
  // 1 degree of latitude is about 111.2 km.
  expect(distanceMeters({ lat: 52, lon: 13 }, [13, 53])).toBeCloseTo(111_195, -1);
  expect(distanceMeters({ lat: 52, lon: 13 }, [13, 52])).toBe(0);
});

test.each(['abc', '0', '-1', '1.5', '01', '99999999999'])(
  'the invalid id %s sends no request',
  async (id) => {
    show(`/places/${id}`);
    await title('Place not found');
    expect(request).not.toHaveBeenCalled();
  },
);

test('a removed place is not found', async () => {
  show('/places/1', 404);
  await title('Place not found');
});

test('a failure can be retried', async () => {
  show('/places/1', 500);
  expect(await screen.findByRole('alert')).toHaveTextContent('could not be loaded');
  request.mockImplementation(async (url) =>
    Response.json(url.endsWith('/clusters') ? clusters : toilet),
  );
  await userEvent.click(screen.getByRole('button', { name: 'Try again' }));
  await title(toilet.name);
});

test('photos have a description and say when they fail', async () => {
  show('/places/1', { images_urls: ['/a.jpg', '/b.jpg'] });
  await title(toilet.name);
  const photo = screen.getByRole('img', { name: 'Photo 2 of 2' });
  photo.dispatchEvent(new Event('error'));
  expect(await screen.findByText('The photo could not be loaded.')).toBeVisible();
});

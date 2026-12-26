import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { MemoryRouter } from 'react-router';
import { beforeEach, expect, test, vi } from 'vitest';
import type { SearchRequest } from '../../api/client';
import { requestLocation, turnLocationOff } from '../../state/location';
import { stubDialog } from '../../test/dialog';
import tags from '../../test/fixtures/tags.json';
import { HomePage } from './HomePage';
import { PlaceList } from './PlaceList';

const NOW = '2027-02-01T12:00';

const answer = (total: number, { limit = 50, offset = 0 } = {}) => ({
  type: 'FeatureCollection',
  total,
  limit,
  offset,
  features: Array.from({ length: Math.max(0, Math.min(limit, total - offset)) }, (_, index) => ({
    type: 'Feature',
    id: offset + index + 1,
    geometry: { type: 'Point', coordinates: [13.4, 52.5] },
    properties: {
      name: `Place ${offset + index + 1}`,
      tags: ['toilet'],
      likes: 0,
      dislikes: 0,
      updated_at: '2026-12-25T12:00:00Z',
      is_open_now: true,
      distance_meters: null,
      user_vote: null,
    },
  })),
});

let requests: SearchRequest[] = [];
/** The number of places for a request, or an HTTP status from 400 for a failure. */
function mockApi(places: (request: SearchRequest) => number) {
  requests = [];
  vi.stubGlobal('fetch', async (url: string, init?: RequestInit) => {
    if (url.endsWith('/tags')) return Response.json(tags);
    const request = JSON.parse(String(init?.body)) as SearchRequest;
    requests.push(request);
    const total = places(request);
    return total >= 400
      ? Response.json({ error: { code: 'X', message: 'x' } }, { status: total })
      : Response.json(answer(total, request.pagination));
  });
}

const show = (query: string, page = <PlaceList />) =>
  render(
    <QueryClientProvider
      client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}
    >
      <MemoryRouter initialEntries={[`/${query}`]}>{page}</MemoryRouter>
    </QueryClientProvider>,
  );

beforeEach(() => {
  turnLocationOff();
  stubDialog();
});

test('the list pages, carries the filters and moves the focus to the first new place', async () => {
  mockApi(() => 60);
  show(`?tags=toilet&at=${NOW}`);
  expect(await screen.findByText('60 places')).toBeVisible();
  expect(screen.getByText('50 of 60 places')).toBeVisible();
  expect(screen.getByRole('link', { name: /^Place 1\D/ })).toHaveAttribute(
    'href',
    '/places/1?tags=toilet&at=2027-02-01T12%3A00',
  );
  await userEvent.click(screen.getByRole('button', { name: 'Show more' }));
  await waitFor(() => expect(screen.getByRole('link', { name: /^Place 51\D/ })).toHaveFocus());
  expect(screen.getAllByRole('listitem')).toHaveLength(60);
  expect(screen.queryByRole('button', { name: 'Show more' })).not.toBeInTheDocument();
});

test('a failed first request offers another try', async () => {
  mockApi(() => 503);
  show('');
  expect(await screen.findByRole('alert')).toHaveTextContent('The places could not be loaded.');
  mockApi(() => 3);
  await userEvent.click(screen.getByRole('button', { name: 'Try again' }));
  expect(await screen.findByText('3 places')).toBeVisible();
});

test('a failed later page keeps the places on screen', async () => {
  mockApi(({ pagination }) => (pagination?.offset ? 503 : 60));
  show(`?at=${NOW}`);
  await userEvent.click(await screen.findByRole('button', { name: 'Show more' }));
  expect(await screen.findByRole('alert')).toHaveTextContent('More places could not be loaded.');
  expect(screen.getAllByRole('listitem')).toHaveLength(50);
  mockApi(() => 60);
  await userEvent.click(screen.getByRole('button', { name: 'Try again' }));
  await waitFor(() => expect(screen.getAllByRole('listitem')).toHaveLength(60));
});

test('an empty list names the filters, and each can be removed', async () => {
  mockApi(({ attribute_filters: filters }) =>
    filters?.is_open_now && filters.tags?.length ? 0 : 5,
  );
  show(`?tags=toilet,wifi&at=${NOW}`);
  expect(
    await screen.findByText('No place matches: Toilet, Wi‑Fi, Open at the selected time'),
  ).toBeVisible();
  expect(screen.getByText('Places with unknown hours are hidden.')).toBeVisible();
  await userEvent.click(
    screen.getByRole('button', { name: 'Remove filter: Open at the selected time' }),
  );
  expect(await screen.findByText('5 places')).toBeVisible();
  expect(screen.getByRole('region', { name: 'Places' })).toHaveFocus();
});

test('a tag without any place has no open data, which is not a failed search', async () => {
  mockApi(({ attribute_filters: filters }) => (filters?.tags?.includes('dog_bowl') ? 0 : 5));
  show('?tags=dog_bowl,toilet');
  expect(await screen.findByText('No open data yet: Dog bowl')).toBeVisible();
  expect(screen.queryByText(/No place matches/)).not.toBeInTheDocument();
});

test.each([
  [0, '20 matching places are closed for the season at this time.'],
  [8, '12 more places are closed for the season.'],
])('places hidden by their season are counted, with %i left', async (open, text) => {
  mockApi(({ at, attribute_filters: filters }) =>
    !filters?.is_open_now ? 30 : at?.includes('-07-') ? 20 : open,
  );
  show(`?tags=drinking_water&at=${NOW}`);
  expect(await screen.findByText(text)).toBeVisible();
  await userEvent.click(screen.getByRole('button', { name: 'Choose a date' }));
  await userEvent.click(screen.getByRole('button', { name: /^Summer day/ }));
  expect(await screen.findByText('20 places')).toBeVisible();
  expect(screen.queryByText(text)).not.toBeInTheDocument();
  expect(screen.getByRole('region', { name: 'Places' })).toHaveFocus();
});

test('the tiles filter by tag and name the tags without data', async () => {
  mockApi(({ attribute_filters: filters }) => (filters?.tags?.includes('dog_bowl') ? 0 : 5));
  show('', <HomePage />);
  expect(
    await screen.findByRole('button', { name: /^Feed a dog\s*No open data yet$/ }),
  ).toBeVisible();
  const toilet = screen.getByRole('button', { name: 'Find toilets' });
  await userEvent.click(toilet);
  expect(toilet).toHaveAttribute('aria-pressed', 'true');
  await waitFor(() =>
    expect(requests).toContainEqual(
      expect.objectContaining({ attribute_filters: { tags: ['toilet'], is_open_now: true } }),
    ),
  );
  expect(screen.getByRole('link', { name: 'Filters: 1 active' })).toHaveAttribute(
    'href',
    '/filters?tags=toilet',
  );
});

test('distance needs a location, and refusing it leaves the list usable', async () => {
  mockApi(() => 5);
  vi.stubGlobal('navigator', {
    ...navigator,
    geolocation: {
      clearWatch: () => {},
      watchPosition: (_: unknown, fail: (error: unknown) => void) =>
        fail({ code: 1, PERMISSION_DENIED: 1 }),
    },
  });
  show('', <HomePage />);
  await waitFor(() => expect(screen.getByText('5 places')).toBeVisible());
  await requestLocation();
  expect(await screen.findByText(/does not share your location/)).toBeVisible();
  expect(screen.getByRole('combobox', { name: 'Sort order' })).toHaveValue('rating');
  expect(screen.getByRole('option', { name: /By distance/ })).toBeDisabled();
  expect(screen.getByText('5 places')).toBeVisible();
});

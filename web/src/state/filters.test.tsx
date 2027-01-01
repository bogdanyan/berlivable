import { act, renderHook } from '@testing-library/react';
import { MemoryRouter, useLocation } from 'react-router';
import { describe, expect, test } from 'vitest';
import {
  DEFAULT_FILTERS,
  parseFilters,
  serializeFilters,
  toClusterRequest,
  toSearchRequest,
  useFilters,
  type Filters,
} from './filters';

const parse = (query: string) => parseFilters(new URLSearchParams(query));
const position = { lat: 52.52, lon: 13.405 };

describe('URL', () => {
  test('defaults apply to an empty URL and stay out of it', () => {
    expect(parse('')).toEqual(DEFAULT_FILTERS);
    expect(serializeFilters(DEFAULT_FILTERS).toString()).toBe('');
  });

  test('a full selection survives a round trip', () => {
    const filters: Filters = {
      tags: ['toilet', 'wifi'],
      flags: ['openNow', 'accessible'],
      sort: 'rating',
      at: '2027-07-15T14:00',
    };
    expect(parseFilters(serializeFilters(filters))).toEqual(filters);
  });

  test('no flags at all differs from the default', () => {
    const params = serializeFilters({ ...DEFAULT_FILTERS, flags: [] });
    expect(params.toString()).toBe('flags=');
    expect(parseFilters(params).flags).toEqual([]);
  });

  test('unknown and unsupported flags, repeated tags and a bad sort are dropped', () => {
    expect(parse('flags=trusted,nope,openNow&tags=wifi,,wifi&sort=age')).toEqual({
      ...DEFAULT_FILTERS,
      tags: ['wifi'],
      flags: ['openNow'],
    });
  });

  test.each([
    '2027-02-30T10:00',
    '2027-07-15T24:00',
    '2027-07-15',
    '2027-07-15T14:00Z',
    '0202-01-15T14:00',
    '2100-01-01T00:00',
    'x',
  ])('an invalid time is ignored: %s', (at) =>
    expect(parse(`at=${encodeURIComponent(at)}`).at).toBeNull(),
  );

  test('other parameters are kept', () => {
    const params = serializeFilters(DEFAULT_FILTERS, new URLSearchParams('z=12&sort=rating'));
    expect(params.toString()).toBe('z=12');
  });
});

describe('API request', () => {
  test('active flags are sent as true and the rest left out', () => {
    expect(
      toClusterRequest({ ...DEFAULT_FILTERS, tags: ['toilet'], at: '2027-07-15T14:00' }),
    ).toEqual({
      attribute_filters: { tags: ['toilet'], is_open_now: true },
      at: '2027-07-15T14:00',
    });
    expect(toClusterRequest({ ...DEFAULT_FILTERS, flags: [] })).toEqual({ attribute_filters: {} });
  });

  test('distance needs a position and becomes rating without one', () => {
    expect(toSearchRequest(DEFAULT_FILTERS, { position })).toMatchObject({
      user_location: position,
      sort: { field: 'DISTANCE', order: 'ASC' },
      pagination: { limit: 50, offset: 0 },
    });
    expect(toSearchRequest(DEFAULT_FILTERS).sort).toEqual({ field: 'LIKES', order: 'DESC' });
  });
});

test('useFilters reads and writes the URL', () => {
  const { result } = renderHook(() => ({ filters: useFilters(), search: useLocation().search }), {
    wrapper: ({ children }) => (
      <MemoryRouter initialEntries={['/?tags=wifi&z=12']}>{children}</MemoryRouter>
    ),
  });
  expect(result.current.filters[0].tags).toEqual(['wifi']);
  act(() => result.current.filters[1]({ sort: 'rating' }));
  expect(result.current.filters[0]).toMatchObject({ tags: ['wifi'], sort: 'rating' });
  expect(result.current.search).toBe('?tags=wifi&z=12&sort=rating');
});

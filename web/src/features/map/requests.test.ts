import { describe, expect, it } from 'vitest';
import type { SearchResponse } from '../../api/client';
import type { Bbox } from '../../state/filters';
import counts from '../../test/fixtures/search-clusters.json';
import places from '../../test/fixtures/search.json';
import { distanceMeters } from '../place/distance';
import {
  ask,
  atPosition,
  bubbleZoom,
  circleAround,
  countInView,
  isNearCity,
  isPartial,
  LOCATION_ZOOM,
  modeFor,
  needsRequest,
  padBox,
  parsePlaceId,
  pickPlace,
  type View,
} from './requests';

const search = places as unknown as SearchResponse;
const BOX: Bbox = [13.3, 52.4, 13.5, 52.6];
const near: View = { bbox: BOX, zoom: 12 };
const far: View = { bbox: BOX, zoom: 9 };
const move = ({ bbox: [w, s, e, n], zoom }: View, by: number, levels = 0): View => ({
  bbox: [w + by, s, e + by, n],
  zoom: zoom + levels,
});

describe('the request area', () => {
  it('chooses counts at zoom 10 and below', () => {
    expect([9, 10, 10.01, 14].map(modeFor)).toEqual(['counts', 'counts', 'places', 'places']);
  });

  it('is larger than the view on every side, but never leaves the world', () => {
    expect(padBox(BOX)).toEqual([13.25, 52.35, 13.55, 52.65]);
    expect(padBox([-179, -89, 179, 89])).toEqual([-180, -90, 180, 90]);
  });
});

describe('needsRequest', () => {
  it('asks first of all', () => expect(needsRequest(null, near, 'pending')).toBe(true));

  it('skips a pan inside the area, also while the answer is on its way', () => {
    expect(needsRequest(ask(near), move(near, 0.04), 'complete')).toBe(false);
    expect(needsRequest(ask(near), move(near, 0.04), 'pending')).toBe(false);
    expect(needsRequest(ask(far), move(far, 0.04), 'complete')).toBe(false);
  });

  it('asks after a pan out of the area', () => {
    expect(needsRequest(ask(near), move(near, 0.06), 'complete')).toBe(true);
  });

  it('asks after any pan when the last answer was not complete', () => {
    expect(needsRequest(ask(near), move(near, 0.01), 'partial')).toBe(true);
    expect(needsRequest(ask(near), move(near, 0.01), 'failed')).toBe(true);
  });

  it('does not repeat an incomplete request for the same view', () => {
    expect(needsRequest(ask(near), near, 'partial')).toBe(false);
    expect(needsRequest(ask(near), near, 'failed')).toBe(false);
  });

  it('asks when the mode changes', () => {
    expect(needsRequest(ask(near), { ...near, zoom: 9 }, 'complete')).toBe(true);
    expect(needsRequest(ask(far), { ...far, zoom: 11 }, 'complete')).toBe(true);
  });

  it('asks after a zoom only for counts, whose grid depends on it', () => {
    const inner: Bbox = [13.35, 52.45, 13.45, 52.55];
    expect(needsRequest(ask(near), { bbox: inner, zoom: 13 }, 'complete')).toBe(false);
    expect(needsRequest(ask(far), { bbox: inner, zoom: 9.9 }, 'complete')).toBe(true);
  });
});

describe('answers', () => {
  it('are partial when the limit was hit; counts never are', () => {
    expect(isPartial({ ...search, total: search.features.length })).toBe(false);
    expect(isPartial({ ...search, total: search.features.length + 1 })).toBe(true);
    expect(isPartial(counts as never)).toBe(false);
  });

  it('are counted inside the view', () => {
    const world: Bbox = [-180, -90, 180, 90];
    expect(countInView(search, world)).toBe(search.features.length);
    expect(countInView(counts as never, world)).toBe(counts.total);
    expect(countInView(search, [0, 0, 1, 1])).toBe(0);
  });
});

describe('taps', () => {
  const a = { id: 1, distance: 5, coordinates: [13, 52] };
  const b = { id: 2, distance: 9, coordinates: [13.1, 52] };

  it('pick the nearest pin', () => {
    expect(pickPlace([b, a], null)).toBe(1);
    expect(pickPlace([a, b], 1)).toBe(1);
    expect(pickPlace([], 1)).toBeNull();
  });

  it('step through places at the same position', () => {
    const twin = { ...a, id: 3 };
    expect(pickPlace([a, twin, b], null)).toBe(1);
    expect(pickPlace([a, twin, b], 1)).toBe(3);
    expect(pickPlace([a, twin, b], 3)).toBe(1);
  });

  it('zoom at least one level closer, up to the maximum', () => {
    expect(bubbleZoom(12, 12.2, 16)).toBe(13);
    expect(bubbleZoom(9, 13, 16)).toBe(13);
    expect(bubbleZoom(9, 20, 16)).toBe(16);
  });
});

it('accepts only a positive number as a place', () => {
  expect(['12', '0', '-1', 'x', '1e3', '', null].map(parsePlaceId)).toEqual([
    12,
    ...Array<null>(6).fill(null),
  ]);
});

it('knows a position far from the city', () => {
  expect(isNearCity({ lat: 52.4, lon: 13.06 })).toBe(true);
  expect(isNearCity({ lat: 53.55, lon: 10 })).toBe(false);
});

it('a rough position opens further out, but still on single places', () => {
  const here = { lat: 52.48, lon: 13.34 };
  expect(atPosition(here, 20).zoom).toBe(LOCATION_ZOOM);
  expect(atPosition(here, 3000).zoom).toBeCloseTo(11.3, 1);
  expect(modeFor(atPosition(here, 100_000).zoom)).toBe('places');
});

it('the accuracy circle is closed and has its radius in metres', () => {
  const here = { lat: 52.48, lon: 13.34 };
  const ring = circleAround(here, 1000);
  expect(ring.at(-1)).toEqual(ring[0]);
  for (const coordinates of ring) {
    expect(Math.abs(distanceMeters(here, coordinates) - 1000)).toBeLessThan(5);
  }
});

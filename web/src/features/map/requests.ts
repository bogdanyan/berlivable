import type { ClusterResponse, Place, SearchResponse } from '../../api/client';
import type { Bbox, Filters, Flag, Position } from '../../state/filters';

/** `counts`: a server grid, far out. `places`: single places, clustered by the map. */
export type Mode = 'counts' | 'places';
export type MapData = ClusterResponse | SearchResponse;

/** What is on screen. */
export interface View {
  bbox: Bbox;
  zoom: number;
}

/** The area a request covers, and the view it was made for. */
export interface Asked {
  mode: Mode;
  view: View;
  box: Bbox;
}

export type Answer = 'pending' | 'failed' | 'partial' | 'complete';

/** The API's maximum. */
export const PLACE_LIMIT = 2000;
const COUNTS_MAX_ZOOM = 10;
/** Added on each side, as a share of the view. */
const PADDING = 0.25;
const SAME_ZOOM = 0.01;

export const modeFor = (zoom: number): Mode => (zoom <= COUNTS_MAX_ZOOM ? 'counts' : 'places');

export function padBox([west, south, east, north]: Bbox, share = PADDING): Bbox {
  const x = (east - west) * share;
  const y = (north - south) * share;
  const round = (value: number) => Number(value.toFixed(5));
  return [
    round(Math.max(west - x, -180)),
    round(Math.max(south - y, -90)),
    round(Math.min(east + x, 180)),
    round(Math.min(north + y, 90)),
  ];
}

export const inBox = ([west, south, east, north]: Bbox, [lon, lat]: readonly number[]): boolean =>
  lon !== undefined &&
  lat !== undefined &&
  lon >= west &&
  lon <= east &&
  lat >= south &&
  lat <= north;

const contains = (outer: Bbox, [west, south, east, north]: Bbox) =>
  inBox(outer, [west, south]) && inBox(outer, [east, north]);

export const ask = (view: View): Asked => ({
  mode: modeFor(view.zoom),
  view,
  box: padBox(view.bbox),
});

const sameView = (a: View, b: View) =>
  a.zoom === b.zoom && a.bbox.every((value, index) => value === b.bbox[index]);

/** Whether the view needs another request, given the last one and how it was answered. */
export function needsRequest(asked: Asked | null, view: View, answer: Answer): boolean {
  if (!asked) return true;
  // A failed or partial answer is not asked for again until the camera moves.
  if (sameView(asked.view, view)) return false;
  if (asked.mode !== modeFor(view.zoom)) return true;
  if (asked.mode === 'counts' && Math.abs(asked.view.zoom - view.zoom) > SAME_ZOOM) return true;
  if (!contains(asked.box, view.bbox)) return true;
  return answer === 'failed' || answer === 'partial';
}

export const isCounts = (data: MapData): data is ClusterResponse => 'cells' in data;

/** The search stopped at its limit, so places are missing. Server counts are always exact. */
export const isPartial = (data: MapData): boolean =>
  !isCounts(data) && data.total > data.features.length;

/** How many places the view shows. For counts, a cell belongs to the view its centroid is in. */
export function countInView(data: MapData, view: Bbox): number {
  if (isCounts(data)) {
    return data.cells.reduce((sum, cell) => sum + (inBox(view, cell.centroid) ? cell.count : 0), 0);
  }
  return data.features.filter(({ geometry }) => inBox(view, geometry.coordinates)).length;
}

/** The smallest search around one place. Other places can share its position. */
export const boxAround = ([lon = 0, lat = 0]: readonly number[]): Bbox =>
  padBox([lon - 0.0001, lat - 0.0001, lon + 0.0001, lat + 0.0001], 0);

/** `place` in the address. */
export function parsePlaceId(value: string | null): number | null {
  const id = value && /^\d{1,9}$/.test(value) ? Number(value) : 0;
  return id > 0 ? id : null;
}

/** The camera zoom after a tap on a bubble: what its places need, but at least one level closer. */
export const bubbleZoom = (current: number, needed: number, max: number): number =>
  Math.min(Math.max(needed, current + 1), max);

export interface Hit {
  id: number;
  /** Pixels between the tap and the pin. */
  distance: number;
  coordinates: readonly number[];
}

/** The nearest pin. Repeated taps step through places that share one position. */
export function pickPlace(hits: Hit[], selected: number | null): number | null {
  const nearest = hits.reduce<Hit | null>(
    (best, hit) => (best && best.distance <= hit.distance ? best : hit),
    null,
  );
  if (!nearest) return null;
  const position = nearest.coordinates.join();
  const stack = [
    ...new Set(hits.filter((hit) => hit.coordinates.join() === position).map(({ id }) => id)),
  ].sort((a, b) => a - b);
  return stack[(stack.indexOf(selected ?? -1) + 1) % stack.length] ?? null;
}

export type Camera = { center: [number, number]; zoom: number };

/** The whole city. */
export const CITY: Bbox = [13.09, 52.34, 13.76, 52.675];
export const PLACE_ZOOM = 16;
export const LOCATION_ZOOM = 14;

/** Far from Berlin the map would open on an area without places. */
export const isNearCity = ({ lat, lon }: Position): boolean => inBox(padBox(CITY, 0.5), [lon, lat]);

/** Metres per pixel at zoom 0 on the equator, for MapLibre's tiles of 512 px. */
const METERS_PER_PIXEL = 78_271.5;
/** Room for the accuracy circle on a phone, in pixels from its middle. */
const CIRCLE_PIXELS = 160;

/** Zooms out for a rough position, so that its accuracy circle fits. */
export const atPosition = ({ lat, lon }: Position, accuracy: number | null = null): Camera => {
  const scale = METERS_PER_PIXEL * Math.cos((lat * Math.PI) / 180);
  const fitting = accuracy ? Math.log2((CIRCLE_PIXELS * scale) / accuracy) : LOCATION_ZOOM;
  return {
    center: [lon, lat],
    zoom: Math.min(Math.max(fitting, COUNTS_MAX_ZOOM + 1), LOCATION_ZOOM),
  };
};

/** A closed ring around the position, `radius` metres away. */
export function circleAround({ lat, lon }: Position, radius: number): [number, number][] {
  const steps = 64;
  const y = radius / 111_195;
  const x = y / Math.cos((lat * Math.PI) / 180);
  return Array.from({ length: steps + 1 }, (_, step) => {
    const angle = ((step % steps) / steps) * 2 * Math.PI;
    return [lon + x * Math.cos(angle), lat + y * Math.sin(angle)];
  });
}
export const findPlace = (data: SearchResponse | undefined, id: number | null): Place | undefined =>
  data?.features.find((place) => place.id === id);

/** "Now" would be wrong at a chosen date and time. */
export const flagKey = (flag: Flag, at: Filters['at']): string =>
  `flags.${flag === 'openNow' && at !== null ? 'openThen' : flag}`;

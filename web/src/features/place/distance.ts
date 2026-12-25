import type { Position } from '../../state/filters';

const EARTH_RADIUS_METERS = 6_371_008.8;
const radians = (degrees: number) => (degrees * Math.PI) / 180;

/** Great-circle distance. `coordinates` are `[longitude, latitude]`. */
export function distanceMeters(from: Position, coordinates: readonly number[]): number {
  const [lon = 0, lat = 0] = coordinates;
  const a =
    Math.sin(radians(lat - from.lat) / 2) ** 2 +
    Math.cos(radians(from.lat)) *
      Math.cos(radians(lat)) *
      Math.sin(radians(lon - from.lon) / 2) ** 2;
  return 2 * EARTH_RADIUS_METERS * Math.asin(Math.sqrt(a));
}

import { useQuery } from '@tanstack/react-query';
import { ApiError, getPlace, searchPlaces, type Place } from '../../api/client';
import { toSearchRequest, type Filters, type Position } from '../../state/filters';
import { boxAround, findPlace } from './requests';

/**
 * The place in the address, also when the filters hide it. The details know the position but not
 * whether it is open, so a small search without filters adds that and the distance.
 */
export function useSelectedPlace(
  id: number | null,
  at: Filters['at'],
  position: Position | null,
  /** The same place among the search results, to show it at once. */
  known: Place | undefined,
) {
  const detail = useQuery({
    queryKey: ['place', id],
    queryFn: ({ signal }) => getPlace(Number(id), signal),
    enabled: id !== null,
    networkMode: 'always',
  });
  const coordinates = known?.geometry.coordinates ?? detail.data?.coordinates;
  const request = toSearchRequest(
    { tags: [], flags: [], sort: 'distance', at },
    { bbox: coordinates && boxAround(coordinates), position },
  );
  const search = useQuery({
    queryKey: ['search', request],
    queryFn: ({ signal }) => searchPlaces(request, signal),
    enabled: id !== null && coordinates !== undefined,
    networkMode: 'always',
  });
  const place = findPlace(search.data, id) ?? known;
  const gone = detail.error instanceof ApiError && detail.error.status === 404;
  return {
    place,
    coordinates,
    gone: !place && gone,
    failed: !place && !gone && (detail.isError || search.isError),
    retry: () => void (detail.isError ? detail.refetch() : search.refetch()),
  };
}

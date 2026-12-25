import { useQuery } from '@tanstack/react-query';
import { useState } from 'react';
import { searchClusters, searchPlaces } from '../../api/client';
import { toClusterRequest, toSearchRequest, type Filters } from '../../state/filters';
import {
  ask,
  countInView,
  isPartial,
  needsRequest,
  PLACE_LIMIT,
  type Answer,
  type Asked,
  type MapData,
  type View,
} from './requests';

/** The query key ties an answer to its request, so a late answer never replaces a newer one. */
function searchOptions(filters: Filters, asked: Asked | null) {
  const bbox = asked?.box;
  const counts = asked?.mode === 'counts';
  const request = toSearchRequest(filters, { bbox, limit: PLACE_LIMIT });
  const countRequest = toClusterRequest(filters, { bbox });
  return {
    queryKey: counts ? ['search-clusters', countRequest] : ['search', request],
    queryFn: ({ signal }: { signal: AbortSignal }): Promise<MapData> =>
      counts ? searchClusters(countRequest, signal) : searchPlaces(request, signal),
    enabled: asked !== null,
  };
}

/** Searches the visible area again when the camera or the filters need it. */
export function useMapSearch(filters: Filters, view: View | null) {
  const [asked, setAsked] = useState<Asked | null>(null);
  const { data, isError, isFetching, fetchStatus, refetch } = useQuery(
    searchOptions(filters, asked),
  );
  // Without a network, TanStack Query waits instead of failing.
  const failed = isError || fetchStatus === 'paused';
  const partial = data !== undefined && isPartial(data);
  const answer: Answer = failed ? 'failed' : !data ? 'pending' : partial ? 'partial' : 'complete';
  if (view && needsRequest(asked, view, answer)) setAsked(ask(view));

  return {
    /** Undefined until the current request is answered; the map then keeps the older places. */
    data,
    failed,
    partial,
    loading: isFetching,
    inView: data && view ? countInView(data, view.bbox) : null,
    retry: () => void refetch(),
  };
}

/** Why the view is empty. Asks only while it is. */
export function useEmptyReason(filters: Filters, view: View | null, empty: boolean) {
  const { tags, flags } = filters;
  const closedRequest = toSearchRequest(
    { ...filters, flags: flags.filter((flag) => flag !== 'openNow') },
    { bbox: view?.bbox, limit: 1 },
  );
  const closed = useQuery({
    queryKey: ['search', closedRequest],
    queryFn: ({ signal }) => searchPlaces(closedRequest, signal),
    enabled: empty && flags.includes('openNow'),
    networkMode: 'always',
  });
  const tagRequest = toSearchRequest({ tags, flags: [], sort: 'rating', at: null }, { limit: 1 });
  const tag = useQuery({
    queryKey: ['search', tagRequest],
    queryFn: ({ signal }) => searchPlaces(tagRequest, signal),
    enabled: empty && tags.length === 1,
    networkMode: 'always',
  });
  return {
    /** Places here that only "open now" hides: closed, out of season, or hours unknown. */
    closed: closed.data?.total ?? 0,
    /** The one selected tag has no places anywhere. */
    noData: tags.length === 1 && tag.data?.total === 0,
  };
}

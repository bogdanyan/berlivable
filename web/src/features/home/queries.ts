import {
  infiniteQueryOptions,
  keepPreviousData,
  queryOptions,
  useQueries,
} from '@tanstack/react-query';
import { searchPlaces } from '../../api/client';
import { DEFAULT_FILTERS, toSearchRequest, type Filters, type Position } from '../../state/filters';

/** Offline a request must fail visibly. By default it would wait and look like loading. */
const failOffline = { networkMode: 'always', refetchOnReconnect: true } as const;

/** `pages` keeps this key apart from a single answer to the same request. */
export const placesQuery = (filters: Filters, position: Position | null) => {
  const request = toSearchRequest(filters, { position });
  return infiniteQueryOptions({
    queryKey: ['search', request, 'pages'],
    queryFn: ({ pageParam, signal }) =>
      searchPlaces(toSearchRequest(filters, { position, offset: pageParam }), signal),
    initialPageParam: 0,
    getNextPageParam: ({ offset, features, total }) =>
      features.length > 0 && offset + features.length < total
        ? offset + features.length
        : undefined,
    placeholderData: keepPreviousData,
    ...failOffline,
  });
};

/** How many places match, without loading them. */
export const countQuery = (filters: Filters) => {
  const request = toSearchRequest(filters, { limit: 1 });
  return queryOptions({
    queryKey: ['search', request],
    queryFn: ({ signal }) => searchPlaces(request, signal),
    select: ({ total }) => total,
    ...failOffline,
  });
};

/** The tags for which there is no place at all, whatever the other filters say. */
export function useTagsWithoutPlaces(tags: readonly string[], enabled = true) {
  return useQueries({
    queries: tags.map((tag) => ({
      ...countQuery({ ...DEFAULT_FILTERS, tags: [tag], flags: [] }),
      staleTime: Infinity,
      enabled,
    })),
    combine: (counts) => ({
      names: tags.filter((_, index) => counts[index]?.data === 0),
      isLoading: counts.some((count) => count.isLoading),
    }),
  });
}

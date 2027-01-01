import { useCallback, useMemo } from 'react';
import { useSearchParams } from 'react-router';
import type { ClusterRequest, SearchRequest } from '../api/client';

/** Display order. */
export const FLAGS = ['openNow', 'accessible', 'petFriendly', 'ownerSubmitted', 'trusted'] as const;
export type Flag = (typeof FLAGS)[number];
/** Shown, but never active: nobody can rate places yet, so this filter would hide them all. */
const UNSUPPORTED_FLAGS: readonly Flag[] = ['trusted'];
export const isSupported = (flag: Flag) => !UNSUPPORTED_FLAGS.includes(flag);
export type SortOption = 'distance' | 'rating';

export interface Filters {
  tags: string[];
  flags: Flag[];
  sort: SortOption;
  /** Local Berlin time without offset, `2027-07-15T14:00`. `null` means now. */
  at: string | null;
}

export interface Position {
  lat: number;
  lon: number;
}

/** `[west, south, east, north]` */
export type Bbox = [number, number, number, number];

export const DEFAULT_FILTERS: Filters = {
  tags: [],
  flags: ['openNow'],
  sort: 'distance',
  at: null,
};

const API_FLAG = {
  openNow: 'is_open_now',
  accessible: 'is_accessible',
  petFriendly: 'is_pet_allowed',
  ownerSubmitted: 'is_owner_verified',
  trusted: 'is_trusted',
} as const satisfies Record<Flag, string>;

const MAX_TAGS = 20;

const list = (value: string | null) => (value ?? '').split(',').filter(Boolean);
const orderFlags = (flags: readonly string[]) =>
  FLAGS.filter((flag) => isSupported(flag) && flags.includes(flag));

/** The range the date picker offers. */
export const MIN_DATE = '2020-01-01';
export const MAX_DATE = '2099-12-31';

export function isValidAt(value: string): boolean {
  if (!/^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}$/.test(value)) return false;
  const day = value.slice(0, 10);
  if (day < MIN_DATE || day > MAX_DATE) return false;
  const date = new Date(`${value}Z`);
  return !Number.isNaN(date.getTime()) && date.toISOString().startsWith(value);
}

export function parseFilters(params: URLSearchParams): Filters {
  const at = params.get('at');
  return {
    tags: [...new Set(list(params.get('tags')))].slice(0, MAX_TAGS),
    flags: params.has('flags') ? orderFlags(list(params.get('flags'))) : DEFAULT_FILTERS.flags,
    sort: params.get('sort') === 'rating' ? 'rating' : 'distance',
    at: at && isValidAt(at) ? at : null,
  };
}

/** Writes the filters into a copy of `base`. Defaults are left out, other parameters are kept. */
export function serializeFilters(filters: Filters, base = new URLSearchParams()): URLSearchParams {
  const params = new URLSearchParams(base);
  const flags = orderFlags(filters.flags).join(',');
  const put = (key: string, value: string, isDefault: boolean) => {
    if (isDefault) params.delete(key);
    else params.set(key, value);
  };
  put('tags', filters.tags.join(','), filters.tags.length === 0);
  put('flags', flags, flags === DEFAULT_FILTERS.flags.join(','));
  put('sort', filters.sort, filters.sort === DEFAULT_FILTERS.sort);
  put('at', filters.at ?? '', filters.at === null);
  return params;
}

/** Without a position the API cannot sort by distance and would answer in id order. */
export const effectiveSort = (sort: SortOption, position: Position | null): SortOption =>
  position ? sort : 'rating';

interface Where {
  position?: Position | null;
  bbox?: Bbox;
}

/** The part both search endpoints share, so that map counts match the places behind them. */
export function toClusterRequest(filters: Filters, { position, bbox }: Where = {}): ClusterRequest {
  return {
    ...(position && { user_location: position }),
    ...(bbox && { spatial_filter: { bbox } }),
    attribute_filters: {
      ...(filters.tags.length > 0 && { tags: filters.tags }),
      ...Object.fromEntries(filters.flags.map((flag) => [API_FLAG[flag], true])),
    },
    ...(filters.at && { at: filters.at }),
  };
}

export function toSearchRequest(
  filters: Filters,
  { limit = 50, offset = 0, ...where }: Where & { limit?: number; offset?: number } = {},
): SearchRequest {
  return {
    ...toClusterRequest(filters, where),
    sort:
      effectiveSort(filters.sort, where.position ?? null) === 'distance'
        ? { field: 'DISTANCE', order: 'ASC' }
        : { field: 'LIKES', order: 'DESC' },
    pagination: { limit, offset },
  };
}

/** The filters in the URL, and a setter that replaces the history entry instead of adding one. */
export function useFilters(): [Filters, (patch: Partial<Filters>) => void] {
  const [params, setParams] = useSearchParams();
  const filters = useMemo(() => parseFilters(params), [params]);
  const update = useCallback(
    (patch: Partial<Filters>) =>
      setParams((current) => serializeFilters({ ...parseFilters(current), ...patch }, current), {
        replace: true,
      }),
    [setParams],
  );
  return [filters, update];
}

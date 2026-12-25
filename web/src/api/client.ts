import type { components } from './types';

type Schemas = components['schemas'];

export type Tag = Schemas['TagOut'];
export type Cluster = Schemas['ClusterOut'];
export type Place = Schemas['PointFeature'];
export type PlaceDetail = Schemas['PointDetail'];
export type SearchRequest = Schemas['SearchRequest'];
export type SearchResponse = Schemas['FeatureCollection'];
export type ClusterRequest = Schemas['ClusterRequest'];
export type ClusterResponse = Schemas['ClusterCollection'];

const BASE = '/api/v1';

/** An answer from the API that is not a success. A failed connection stays a `TypeError`. */
export class ApiError extends Error {
  override name = 'ApiError';

  constructor(
    readonly status: number,
    /** A code from the API's error table, or `UNKNOWN` when the body is not an error envelope. */
    readonly code: string,
    message: string,
  ) {
    super(message);
  }
}

async function toApiError(response: Response): Promise<ApiError> {
  const body = (await response.json().catch(() => null)) as Partial<
    Schemas['ErrorEnvelope']
  > | null;
  return new ApiError(
    response.status,
    body?.error?.code ?? 'UNKNOWN',
    body?.error?.message ?? response.statusText,
  );
}

async function get<T>(path: string, signal?: AbortSignal): Promise<T> {
  const response = await fetch(BASE + path, { signal });
  if (!response.ok) throw await toApiError(response);
  return (await response.json()) as T;
}

async function post<T>(path: string, body: unknown, signal?: AbortSignal): Promise<T> {
  const response = await fetch(BASE + path, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(body),
    signal,
  });
  if (!response.ok) throw await toApiError(response);
  return (await response.json()) as T;
}

export const getTags = async (signal?: AbortSignal): Promise<Tag[]> =>
  (await get<Schemas['TagListResponse']>('/tags', signal)).items;

export const getClusters = async (signal?: AbortSignal): Promise<Cluster[]> =>
  (await get<Schemas['ClusterListResponse']>('/clusters', signal)).items;

export const searchPlaces = (body: SearchRequest, signal?: AbortSignal) =>
  post<SearchResponse>('/utilities/search', body, signal);

/** Counts over a grid. `spatial_filter.bbox` is required by the API. */
export const searchClusters = (body: ClusterRequest, signal?: AbortSignal) =>
  post<ClusterResponse>('/utilities/search/clusters', body, signal);

export const getPlace = (id: number, signal?: AbortSignal) =>
  get<PlaceDetail>(`/utilities/${id}`, signal);

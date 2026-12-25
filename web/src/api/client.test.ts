import { expect, test, vi } from 'vitest';
import detail from '../test/fixtures/detail-toilet.json';
import clusters from '../test/fixtures/search-clusters.json';
import search from '../test/fixtures/search.json';
import tags from '../test/fixtures/tags.json';
import { getPlace, getTags, searchClusters, searchPlaces } from './client';

function answer(body: unknown, status = 200) {
  const fetchMock = vi.fn<typeof fetch>(async () => Response.json(body, { status }));
  vi.stubGlobal('fetch', fetchMock);
  return fetchMock;
}

test('reads are GETs below /api/v1', async () => {
  const { signal } = new AbortController();
  const fetchMock = answer(tags);
  expect(await getTags(signal)).toEqual(tags.items);
  expect(fetchMock).toHaveBeenCalledWith('/api/v1/tags', { signal });

  answer(detail);
  expect((await getPlace(detail.id)).name).toBe(detail.name);
});

test('searches post their filters as JSON', async () => {
  const fetchMock = answer(search);
  const body = { pagination: { limit: 40, offset: 0 } };
  expect((await searchPlaces(body)).total).toBe(search.total);
  expect(fetchMock.mock.calls[0]?.[0]).toBe('/api/v1/utilities/search');
  expect(fetchMock.mock.calls[0]?.[1]).toMatchObject({
    method: 'POST',
    body: JSON.stringify(body),
  });

  answer(clusters);
  const result = await searchClusters({ spatial_filter: { bbox: [13.05, 52.3, 13.8, 52.7] } });
  expect(result.cells.reduce((sum, cell) => sum + cell.count, 0)).toBe(result.total);
});

test('an error answer becomes an ApiError with the code from the envelope', async () => {
  answer({ error: { code: 'NOT_FOUND', message: 'No such place.' } }, 404);
  await expect(getPlace(1)).rejects.toMatchObject({
    name: 'ApiError',
    status: 404,
    code: 'NOT_FOUND',
    message: 'No such place.',
  });
});

test('an error without an envelope still carries its status', async () => {
  vi.stubGlobal('fetch', async () => new Response('<html>', { status: 502 }));
  await expect(getTags()).rejects.toMatchObject({ status: 502, code: 'UNKNOWN' });
});

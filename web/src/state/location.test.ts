import { afterEach, beforeEach, expect, test, vi } from 'vitest';
import { act, renderHook } from '@testing-library/react';
import {
  isApproximate,
  requestLocation,
  restoreLocation,
  turnLocationOff,
  useLocationState,
} from './location';

type Success = (position: {
  coords: { latitude: number; longitude: number; accuracy: number };
}) => void;
type Failure = (error: { code: number; PERMISSION_DENIED: number }) => void;

const clearWatch = vi.fn();
const HERE = { coords: { latitude: 52.52, longitude: 13.4, accuracy: 10 } };

function mockBrowser(
  answer: (success: Success, failure: Failure) => void,
  permission: PermissionState = 'prompt',
) {
  const watchPosition = vi.fn(answer);
  vi.stubGlobal('navigator', {
    geolocation: { watchPosition, clearWatch },
    permissions: { query: async () => ({ state: permission }) },
  });
  return watchPosition;
}

beforeEach(() => clearWatch.mockClear());
afterEach(() => {
  // Stops a search that a test left running, while its browser is still there.
  turnLocationOff();
  vi.useRealTimers();
});

test('a granted request returns the position and stores only the wish', async () => {
  mockBrowser((success) => success(HERE));
  expect(await requestLocation()).toEqual({
    status: 'on',
    position: { lat: 52.52, lon: 13.4 },
    accuracy: 10,
  });
  expect(localStorage.getItem('location')).toBe('on');
});

test('refusal and failure are told apart', async () => {
  mockBrowser((_, failure) => failure({ code: 1, PERMISSION_DENIED: 1 }));
  expect((await requestLocation()).status).toBe('denied');
  mockBrowser((_, failure) => failure({ code: 3, PERMISSION_DENIED: 1 }));
  expect((await requestLocation()).status).toBe('unavailable');
});

test('locating again keeps the last position until the answer', async () => {
  mockBrowser((success) => success(HERE));
  await requestLocation();
  mockBrowser(() => {});
  void requestLocation();
  expect(renderHook(() => useLocationState()).result.current).toEqual({
    status: 'locating',
    position: { lat: 52.52, lon: 13.4 },
    accuracy: 10,
  });
});

test('a failed attempt is reported and keeps the known position; a refusal clears it', async () => {
  mockBrowser((success) => success(HERE));
  await requestLocation();
  const { result } = renderHook(() => useLocationState());
  mockBrowser((_, failure) => failure({ code: 3, PERMISSION_DENIED: 1 }));
  let outcome;
  await act(async () => (outcome = await requestLocation()));
  expect(outcome).toEqual({ status: 'unavailable', position: null, accuracy: null });
  expect(result.current).toEqual({
    status: 'on',
    position: { lat: 52.52, lon: 13.4 },
    accuracy: 10,
  });
  mockBrowser((_, failure) => failure({ code: 1, PERMISSION_DENIED: 1 }));
  await act(async () => void (await requestLocation()));
  expect(result.current).toEqual({ status: 'denied', position: null, accuracy: null });
});

test('switching off wins over a late answer', async () => {
  let answer: Success = () => {};
  mockBrowser((success) => (answer = success));
  const request = requestLocation();
  turnLocationOff();
  expect(clearWatch).toHaveBeenCalledOnce();
  answer(HERE);
  expect(await request).toEqual({ status: 'off', position: null, accuracy: null });
  expect(localStorage.getItem('location')).toBeNull();
});

test('a page load locates only after an earlier choice and without a prompt', async () => {
  const unasked = mockBrowser((success) => success(HERE), 'granted');
  await restoreLocation();
  expect(unasked).not.toHaveBeenCalled();

  localStorage.setItem('location', 'on');
  const prompting = mockBrowser((success) => success(HERE), 'prompt');
  await restoreLocation();
  expect(prompting).not.toHaveBeenCalled();

  const granted = mockBrowser((success) => success(HERE), 'granted');
  await restoreLocation();
  expect(granted).toHaveBeenCalledOnce();
});

const at = (latitude: number, accuracy: number) => ({
  coords: { latitude, longitude: 13.4, accuracy },
});

test('a rough position shows at once, and a good one replaces it and ends the search', async () => {
  let answer: Success = () => {};
  const watchPosition = mockBrowser((success) => (answer = success));
  const { result } = renderHook(() => useLocationState());
  const request = requestLocation();
  expect(watchPosition).toHaveBeenCalledWith(
    expect.anything(),
    expect.anything(),
    expect.objectContaining({ enableHighAccuracy: true }),
  );
  act(() => answer(at(52.46, 3000)));
  expect(result.current).toMatchObject({ status: 'locating', position: { lat: 52.46 } });
  await act(async () => {
    answer(at(52.48, 12));
    await request;
  });
  expect(result.current).toMatchObject({ status: 'on', position: { lat: 52.48 }, accuracy: 12 });
  expect(clearWatch).toHaveBeenCalledOnce();
});

test('without a good position the best one counts, and is marked as approximate', async () => {
  vi.useFakeTimers();
  let answer: Success = () => {};
  mockBrowser((success) => (answer = success));
  const request = requestLocation();
  answer(at(52.46, 3000));
  answer(at(52.47, 900));
  answer(at(52.4, 2000));
  await vi.advanceTimersByTimeAsync(5000);
  const found = await request;
  expect(found).toMatchObject({ status: 'on', position: { lat: 52.47 }, accuracy: 900 });
  expect(isApproximate(found)).toBe(true);
  expect(isApproximate({ ...found, accuracy: 60 })).toBe(false);
  expect(clearWatch).toHaveBeenCalledOnce();
});

test('a passing error after a rough position does not end the search', async () => {
  let answer: Success = () => {};
  let fail: Failure = () => {};
  mockBrowser((success, failure) => ([answer, fail] = [success, failure]));
  const request = requestLocation();
  answer(at(52.46, 3000));
  fail({ code: 2, PERMISSION_DENIED: 1 });
  answer(at(52.48, 10));
  expect(await request).toMatchObject({ status: 'on', accuracy: 10 });
});

test('a much better position shows before the search ends', () => {
  let answer: Success = () => {};
  mockBrowser((success) => (answer = success));
  void requestLocation();
  answer(at(52.46, 3000));
  answer(at(52.48, 80));
  expect(renderHook(() => useLocationState()).result.current).toMatchObject({
    status: 'locating',
    accuracy: 80,
  });
});

test('a rough result replaces a better known position only when that is old', async () => {
  vi.useFakeTimers();
  mockBrowser((success) => success(HERE));
  await requestLocation();
  mockBrowser((success) => success(at(52.46, 3000)));
  let request = requestLocation();
  await vi.advanceTimersByTimeAsync(5000);
  expect(await request).toMatchObject({ status: 'on', accuracy: 10 });
  await vi.advanceTimersByTimeAsync(60_000);
  request = requestLocation();
  await vi.advanceTimersByTimeAsync(5000);
  expect(await request).toMatchObject({ status: 'on', accuracy: 3000 });
});

test('a good position always replaces the known one, because the person may have moved', async () => {
  mockBrowser((success) => success(HERE));
  await requestLocation();
  mockBrowser((success) => success(at(52.48, 20)));
  expect(await requestLocation()).toMatchObject({ position: { lat: 52.48 }, accuracy: 20 });
});

test('a newer request replaces the one that is running', async () => {
  let answer: Success = () => {};
  mockBrowser((success) => (answer = success));
  const first = requestLocation();
  answer(at(52.46, 3000));
  const second = requestLocation();
  expect((await first).status).toBe('locating');
  answer(at(52.48, 10));
  expect(await second).toMatchObject({ status: 'on', accuracy: 10 });
});

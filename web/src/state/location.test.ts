import { beforeEach, expect, test, vi } from 'vitest';
import { act, renderHook } from '@testing-library/react';
import { requestLocation, restoreLocation, turnLocationOff, useLocationState } from './location';

type Success = (position: { coords: { latitude: number; longitude: number } }) => void;
type Failure = (error: { code: number; PERMISSION_DENIED: number }) => void;

const HERE = { coords: { latitude: 52.52, longitude: 13.4 } };

function mockBrowser(
  answer: (success: Success, failure: Failure) => void,
  permission: PermissionState = 'prompt',
) {
  const getCurrentPosition = vi.fn(answer);
  vi.stubGlobal('navigator', {
    geolocation: { getCurrentPosition },
    permissions: { query: async () => ({ state: permission }) },
  });
  return getCurrentPosition;
}

beforeEach(() => turnLocationOff());

test('a granted request returns the position and stores only the wish', async () => {
  mockBrowser((success) => success(HERE));
  expect(await requestLocation()).toEqual({ status: 'on', position: { lat: 52.52, lon: 13.4 } });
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
  });
});

test('a failed attempt is reported and keeps the known position; a refusal clears it', async () => {
  mockBrowser((success) => success(HERE));
  await requestLocation();
  const { result } = renderHook(() => useLocationState());
  mockBrowser((_, failure) => failure({ code: 3, PERMISSION_DENIED: 1 }));
  let outcome;
  await act(async () => (outcome = await requestLocation()));
  expect(outcome).toEqual({ status: 'unavailable', position: null });
  expect(result.current).toEqual({ status: 'on', position: { lat: 52.52, lon: 13.4 } });
  mockBrowser((_, failure) => failure({ code: 1, PERMISSION_DENIED: 1 }));
  await act(async () => void (await requestLocation()));
  expect(result.current).toEqual({ status: 'denied', position: null });
});

test('switching off wins over a late answer', async () => {
  let answer: Success = () => {};
  mockBrowser((success) => (answer = success));
  const request = requestLocation();
  turnLocationOff();
  answer(HERE);
  expect(await request).toEqual({ status: 'off', position: null });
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

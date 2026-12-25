import { useSyncExternalStore } from 'react';
import type { Position } from './filters';

/**
 * `off`: not asked, or switched off. `denied`: the browser refuses. `unavailable`: allowed, but no
 * position was found.
 */
export type LocationStatus = 'off' | 'locating' | 'on' | 'denied' | 'unavailable';

export interface LocationState {
  status: LocationStatus;
  /** Set while `status` is `on`, and kept while locating again. In memory only, never stored. */
  position: Position | null;
}

/** Holds only the wish to use the location, not the location itself. */
const STORAGE_KEY = 'location';
const OFF: LocationState = { status: 'off', position: null };

let state = OFF;
/** Each request or switch-off gets a number, so that a late answer cannot undo a newer choice. */
let attempt = 0;
const listeners = new Set<() => void>();

function set(next: LocationState) {
  state = next;
  listeners.forEach((listener) => listener());
}

function remember(wanted: boolean) {
  try {
    if (wanted) localStorage.setItem(STORAGE_KEY, 'on');
    else localStorage.removeItem(STORAGE_KEY);
  } catch {
    // The choice then lasts until the page is reloaded.
  }
}

/**
 * May open the browser's permission prompt: call it only after a user action. Never rejects, and
 * returns the outcome. A position that is already known survives a failed attempt, but not a refusal.
 */
export function requestLocation(): Promise<LocationState> {
  const current = ++attempt;
  return new Promise((resolve) => {
    const finish = (next: LocationState) => {
      if (current === attempt) {
        if (next.status === 'on') remember(true);
        if (next.status === 'denied') remember(false);
        const keep = next.status === 'unavailable' && state.position;
        set(keep ? { status: 'on', position: state.position } : next);
        resolve(next);
      } else resolve(state);
    };
    if (!('geolocation' in navigator)) {
      finish({ status: 'unavailable', position: null });
      return;
    }
    set({ status: 'locating', position: state.position });
    navigator.geolocation.getCurrentPosition(
      ({ coords }) =>
        finish({ status: 'on', position: { lat: coords.latitude, lon: coords.longitude } }),
      (error) =>
        finish({
          status: error.code === error.PERMISSION_DENIED ? 'denied' : 'unavailable',
          position: null,
        }),
      { maximumAge: 60_000, timeout: 10_000 },
    );
  });
}

export function turnLocationOff() {
  attempt++;
  remember(false);
  set(OFF);
}

/** On page load: locates again only if the person chose so before and no prompt can appear. */
export async function restoreLocation(): Promise<void> {
  try {
    if (localStorage.getItem(STORAGE_KEY) !== 'on') return;
    const before = attempt;
    const permission = await navigator.permissions.query({ name: 'geolocation' });
    if (permission.state === 'granted' && before === attempt) await requestLocation();
  } catch {
    // Without storage or the permissions API, the location stays off until asked for.
  }
}

const subscribe = (listener: () => void) => {
  listeners.add(listener);
  return () => listeners.delete(listener);
};
const getState = () => state;

export const useLocationState = (): LocationState => useSyncExternalStore(subscribe, getState);

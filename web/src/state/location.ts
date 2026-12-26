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
  /** The person is within this many metres of `position`. `null` without a position. */
  accuracy: number | null;
}

/** Holds only the wish to use the location, not the location itself. */
const STORAGE_KEY = 'location';
const OFF: LocationState = { status: 'off', position: null, accuracy: null };
/** Metres. A position this good ends the search. */
const GOOD_ACCURACY = 50;
/** How long to wait for a better position after the first one, which is often rough on phones. */
const REFINE_MS = 5_000;
/** Metres. Also what a phone gives when its owner shares only the approximate location. */
const APPROXIMATE = 300;
/** A known position this recent is kept if the search finds no good one and it is more accurate. */
const RECENT_MS = 60_000;

let state = OFF;
/** When `state.position` was found. */
let foundAt = 0;
/** Counts requests and switch-offs, so that a page load cannot undo a newer choice. */
let attempt = 0;
/** Stops the search that is running, if any. */
let cancel = () => {};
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

/** Too rough for distances to be reliable. */
export const isRough = (accuracy: number | null): boolean =>
  accuracy !== null && accuracy > APPROXIMATE;

/** The search is over and found only a rough position. */
export const isApproximate = ({ status, accuracy }: LocationState): boolean =>
  status === 'on' && isRough(accuracy);

/**
 * May open the browser's permission prompt: call it only after a user action. Never rejects, and
 * returns the outcome; `locating` means that a newer request replaced this one. The first position
 * shows at once, and better ones within a few seconds replace it. A position that is already known
 * survives a failed attempt, but not a refusal.
 */
export function requestLocation(): Promise<LocationState> {
  attempt++;
  cancel();
  return new Promise((resolve) => {
    if (!('geolocation' in navigator)) {
      const next: LocationState = { ...OFF, status: 'unavailable' };
      set(state.position ? { ...state, status: 'on' } : next);
      resolve(next);
      return;
    }
    let best: LocationState | null = null;
    let done = false;
    let watch: number | null = null;
    let timer: ReturnType<typeof setTimeout> | undefined;
    const stop = () => {
      done = true;
      clearTimeout(timer);
      if (watch !== null) navigator.geolocation.clearWatch(watch);
    };
    const finish = (next: LocationState) => {
      stop();
      cancel = () => {};
      if (next.status === 'denied') remember(false);
      const keep = next.status === 'unavailable' && state.position;
      set(keep ? { ...state, status: 'on' } : next);
      resolve(next);
    };
    const finishWith = (found: LocationState) => {
      const keep =
        (found.accuracy ?? Infinity) > GOOD_ACCURACY &&
        state.accuracy !== null &&
        state.accuracy < (found.accuracy ?? Infinity) &&
        Date.now() - foundAt < RECENT_MS;
      if (!keep) foundAt = Date.now();
      finish(keep ? { ...state, status: 'on' } : found);
    };
    cancel = () => {
      stop();
      resolve(state);
    };

    set({ ...state, status: 'locating' });
    watch = navigator.geolocation.watchPosition(
      ({ coords: { latitude: lat, longitude: lon, accuracy } }) => {
        if (done) return;
        if (!best?.accuracy || accuracy <= best.accuracy) {
          best = { status: 'on', position: { lat, lon }, accuracy };
        }
        if (accuracy <= GOOD_ACCURACY) {
          remember(true);
          finishWith(best);
          return;
        }
        // Each published position searches again, so only clear improvements count.
        if (state.accuracy === null || accuracy <= state.accuracy / 2) {
          foundAt = Date.now();
          set({ ...best, status: 'locating' });
        }
        if (timer === undefined) {
          remember(true);
          timer = setTimeout(() => best && finishWith(best), REFINE_MS);
        }
      },
      (error) => {
        if (done) return;
        if (error.code === error.PERMISSION_DENIED) finish({ ...OFF, status: 'denied' });
        // Other errors can pass, and the timer ends the search once there is a position.
        else if (!best) finish({ ...OFF, status: 'unavailable' });
      },
      { enableHighAccuracy: true, timeout: 15_000 },
    );
    // The answer can come before the number of the watch is known.
    if (done) navigator.geolocation.clearWatch(watch);
  });
}

export function turnLocationOff() {
  attempt++;
  remember(false);
  set(OFF);
  cancel();
  cancel = () => {};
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

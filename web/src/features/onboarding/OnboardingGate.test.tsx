import { render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { MemoryRouter } from 'react-router';
import { afterEach, expect, test, vi } from 'vitest';
import { turnLocationOff } from '../../state/location';
import { OnboardingGate } from './OnboardingGate';

const show = (path = '/') =>
  render(
    <MemoryRouter initialEntries={[path]}>
      <OnboardingGate>
        <p>The app</p>
      </OnboardingGate>
    </MemoryRouter>,
  );
const click = (name: string) => userEvent.click(screen.getByRole('button', { name }));

afterEach(() => {
  turnLocationOff();
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

test('is shown once and can be skipped', async () => {
  const { unmount } = show();
  expect(screen.queryByText('The app')).toBeNull();
  await click('Skip');
  expect(screen.getByText('The app')).toBeVisible();
  expect(localStorage.getItem('onboarded')).toBe('yes');
  unmount();
  show();
  expect(screen.getByText('The app')).toBeVisible();
});

test.each(['/map', '/places/1', '/?tags=toilet'])('does not interrupt %s', (path) => {
  show(path);
  expect(screen.getByText('The app')).toBeVisible();
  expect(localStorage.getItem('onboarded')).toBeNull();
});

test('asks for the location only on request, and does not wait for the answer', async () => {
  const watchPosition = vi.fn();
  vi.stubGlobal('navigator', { geolocation: { watchPosition, clearWatch: () => {} } });
  vi.spyOn(window, 'scrollTo').mockReturnValue();
  show();
  await click('Next');
  expect(screen.getByRole('heading', { level: 1 })).toHaveFocus();
  expect(watchPosition).not.toHaveBeenCalled();
  await click('Use my location');
  expect(watchPosition).toHaveBeenCalledOnce();
  expect(screen.getByText('The app')).toBeVisible();
});

test('works when storage is blocked', async () => {
  const blocked = () => {
    throw new DOMException('blocked', 'SecurityError');
  };
  vi.spyOn(Storage.prototype, 'getItem').mockImplementation(blocked);
  vi.spyOn(Storage.prototype, 'setItem').mockImplementation(blocked);
  vi.spyOn(window, 'scrollTo').mockReturnValue();
  show();
  await click('Next');
  await click('Not now');
  expect(screen.getByText('The app')).toBeVisible();
});

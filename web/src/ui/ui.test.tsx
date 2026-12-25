import { act, fireEvent, render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { MemoryRouter } from 'react-router';
import { afterEach, expect, test, vi } from 'vitest';
import { PrimaryButton } from './Button';
import { formatDistance } from './format';
import { PlaceListTile } from './PlaceListTile';
import { RatingButtons } from './RatingButtons';
import { ToggleSettingRow } from './SettingRow';
import { ToastProvider, useToast } from './Toast';

afterEach(() => vi.useRealTimers());

test('distances switch to kilometres at the rounded value', () => {
  expect(formatDistance(129.4, 'en')).toBe('129 m');
  expect(formatDistance(999.6, 'en')).toBe('1.0 km');
  expect(formatDistance(1240, 'de')).toBe('1,2 km');
});

test('a place names its tags and says when the hours are unknown', () => {
  render(
    <MemoryRouter>
      <PlaceListTile
        to="/places/1"
        name="Library"
        tags={['wifi', 'cooling', 'toilet', 'dog_bowl', 'baby_changing']}
        openNow={null}
      />
    </MemoryRouter>,
  );
  const link = screen.getByRole('link', { name: /Library.*Wi‑Fi.*1 more.*Hours unknown/ });
  expect(link).toHaveAttribute('href', '/places/1');
  expect(screen.getByText('Library')).toHaveAttribute('lang', 'de');
  expect(link).not.toHaveTextContent(/\d m\b/);
});

test('a loading button keeps its name and ignores clicks', async () => {
  const onClick = vi.fn();
  render(
    <PrimaryButton loading onClick={onClick}>
      Share location
    </PrimaryButton>,
  );
  await userEvent.click(screen.getByRole('button', { name: 'Share location' }));
  expect(onClick).not.toHaveBeenCalled();
});

test('a click on the text of a toggle row changes the switch', async () => {
  const onChange = vi.fn();
  render(
    <ToggleSettingRow
      icon="paw"
      title="Pets"
      description="Welcome"
      checked={false}
      onChange={onChange}
    />,
  );
  expect(screen.getByRole('switch', { name: 'Pets' })).toHaveAccessibleDescription('Welcome');
  await userEvent.click(screen.getByText('Welcome'));
  expect(onChange).toHaveBeenCalledExactlyOnceWith(true);
});

test('rating shows the counts and only announces that voting comes later', async () => {
  render(<RatingButtons likes={24} dislikes={2} />);
  await userEvent.click(screen.getByRole('button', { name: 'Thumbs up: 24' }));
  expect(screen.getByText('Will be supported in future versions')).toBeVisible();
});

test('a toast goes away by itself, but not while the pointer is on it', () => {
  vi.useFakeTimers();
  const Trigger = () => {
    const showToast = useToast();
    return <button onClick={() => showToast({ message: 'Copied' })}>Copy</button>;
  };
  render(
    <ToastProvider>
      <Trigger />
    </ToastProvider>,
  );
  const status = screen.getByRole('status');
  fireEvent.click(screen.getByRole('button', { name: 'Copy' }));
  expect(status).toHaveTextContent('Copied');
  fireEvent.pointerEnter(status.parentElement as HTMLElement);
  act(() => vi.advanceTimersByTime(10_000));
  expect(status).toHaveTextContent('Copied');
  fireEvent.pointerLeave(status.parentElement as HTMLElement);
  act(() => vi.advanceTimersByTime(7_900));
  expect(status).toHaveTextContent('Copied');
  act(() => vi.advanceTimersByTime(100));
  expect(status).toBeEmptyDOMElement();
});

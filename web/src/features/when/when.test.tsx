import { render, screen, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { MemoryRouter, useLocation } from 'react-router';
import { beforeEach, expect, test } from 'vitest';
import { stubDialog } from '../../test/dialog';
import { berlinTime, formatAt, isValidDate, nextSummerDay, sameTimeInJuly } from './berlinTime';
import { WhenControl } from './WhenControl';
import { WhenNotice } from './WhenNotice';

beforeEach(stubDialog);

const Address = () => <output>{decodeURIComponent(useLocation().search)}</output>;
const address = () => document.querySelector('output')?.textContent;

const show = (query = '') =>
  render(
    <MemoryRouter initialEntries={[`/${query}`]}>
      <WhenControl />
      <WhenNotice />
      <Address />
    </MemoryRouter>,
  );

test('the Berlin time does not depend on the timezone of the browser', () => {
  expect(berlinTime(new Date('2026-12-25T23:30:00Z'))).toBe('2026-12-26T00:30');
  expect(berlinTime(new Date('2027-07-15T12:00:00Z'))).toBe('2027-07-15T14:00');
  expect(formatAt('2027-07-15T14:00', 'de', 'medium')).toBe('15.07.2027, 14:00');
});

test('the summer day is the next working day in mid-July', () => {
  expect(nextSummerDay('2026-12-25T17:00')).toBe('2027-07-15T14:00');
  expect(nextSummerDay('2027-07-15T14:01')).toBe('2028-07-20T14:00');
});

test('the season is compared at the same weekday and time in July', () => {
  // 25 December 2026 and 17 July 2026 are Fridays.
  expect(sameTimeInJuly('2026-12-25T16:45')).toBe('2026-07-17T16:45');
  expect(sameTimeInJuly('2026-07-02T16:45')).toBeNull();
});

test('impossible and far dates are refused', () => {
  expect(isValidDate('2028-02-29')).toBe(true);
  for (const date of ['', '2027-02-29', '0202-07-15', '20270-07-15']) {
    expect(isValidDate(date), date).toBe(false);
  }
});

test('a chosen date and time are written to the URL and named', async () => {
  show('?tags=wifi');
  await userEvent.click(screen.getByRole('button', { name: 'Time: now' }));
  const dialog = within(screen.getByRole('dialog', { name: 'Date and time' }));
  const date = dialog.getByLabelText('Date');
  await userEvent.clear(date);
  await userEvent.click(dialog.getByRole('button', { name: 'Show' }));
  expect(date).toHaveFocus();
  expect(date).toHaveAccessibleDescription('Enter a full date between 2020 and 2099.');
  expect(address()).toBe('?tags=wifi');

  await userEvent.type(date, '2027-08-02');
  await userEvent.clear(dialog.getByLabelText('Time'));
  await userEvent.type(dialog.getByLabelText('Time'), '09:30');
  await userEvent.click(dialog.getByRole('button', { name: 'Show' }));
  expect(address()).toBe('?tags=wifi&at=2027-08-02T09:30');
  expect(screen.queryByRole('dialog')).not.toBeInTheDocument();
  expect(screen.getByText(/Selected moment: Monday, August 2, 2027/)).toBeVisible();
});

test('cancelling changes nothing', async () => {
  show('?at=2027-07-15T14:00');
  await userEvent.click(screen.getByRole('button', { name: /^Time: Jul 15, 2027/ }));
  expect(screen.getByLabelText('Date')).toHaveValue('2027-07-15');
  await userEvent.clear(screen.getByLabelText('Date'));
  await userEvent.click(screen.getByRole('button', { name: 'Cancel' }));
  expect(address()).toBe('?at=2027-07-15T14:00');
});

test('the notice resets the time and leaves the focus on the control', async () => {
  show('?at=2027-07-15T14:00');
  await userEvent.click(screen.getByRole('button', { name: 'Back to now' }));
  expect(address()).toBe('');
  expect(screen.getByRole('button', { name: 'Time: now' })).toHaveFocus();
  expect(screen.queryByText(/Selected moment/)).not.toBeInTheDocument();
});

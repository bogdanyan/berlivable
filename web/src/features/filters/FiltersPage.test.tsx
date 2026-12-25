import { render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { MemoryRouter, useLocation } from 'react-router';
import { expect, test } from 'vitest';
import { FiltersPage } from './FiltersPage';

const Address = () => {
  const { pathname, search } = useLocation();
  return <output>{decodeURIComponent(pathname + search)}</output>;
};
const address = () => document.querySelector('output')?.textContent;

function show(address: string) {
  window.history.replaceState(null, '', address);
  render(
    <MemoryRouter initialEntries={[address]}>
      <FiltersPage />
      <Address />
    </MemoryRouter>,
  );
}

test('the switches edit a draft, and Apply writes it with the other filters', async () => {
  show('/filters?tags=wifi');
  expect(screen.getAllByRole('switch')).toHaveLength(5);
  expect(screen.getByRole('switch', { name: 'Open now' })).toBeChecked();
  await userEvent.click(screen.getByRole('switch', { name: 'Open now' }));
  await userEvent.click(screen.getByRole('switch', { name: 'Trusted places' }));
  expect(address()).toBe('/filters?tags=wifi');
  await userEvent.click(screen.getByRole('button', { name: 'Apply' }));
  expect(address()).toBe('/?tags=wifi&flags=trusted');
});

test('Reset brings back the defaults in the draft only', async () => {
  show('/filters?flags=accessible,trusted');
  await userEvent.click(screen.getByRole('button', { name: 'Reset' }));
  expect(screen.getByRole('switch', { name: 'Open now' })).toBeChecked();
  expect(screen.getByRole('switch', { name: 'Trusted places' })).not.toBeChecked();
  expect(address()).toBe('/filters?flags=accessible,trusted');
});

import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { render, screen } from '@testing-library/react';
import { createMemoryRouter, RouterProvider } from 'react-router';
import { expect, test, vi } from 'vitest';
import { routes } from './routes';

vi.mock('../features/suggest/SuggestPage', () => ({
  SuggestPage: () => {
    throw new Error('broken');
  },
}));

test('a page that fails to render keeps the navigation and offers a way out', async () => {
  vi.spyOn(console, 'error').mockImplementation(() => {});
  vi.stubGlobal('scrollTo', vi.fn());
  localStorage.setItem('onboarded', 'yes');
  render(
    <QueryClientProvider client={new QueryClient()}>
      <RouterProvider router={createMemoryRouter(routes, { initialEntries: ['/suggest'] })} />
    </QueryClientProvider>,
  );
  expect(await screen.findByRole('heading', { level: 1 })).toHaveTextContent(
    'Something went wrong',
  );
  expect(screen.getByRole('navigation', { name: 'Main navigation' })).toBeInTheDocument();
  expect(screen.getByRole('button', { name: 'Reload the page' })).toBeInTheDocument();
  expect(screen.getByRole('link', { name: 'Go to the home page' })).toHaveAttribute('href', '/');
});

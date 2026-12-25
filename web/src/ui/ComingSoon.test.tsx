import { render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { expect, test, vi } from 'vitest';
import { ComingSoon } from './ComingSoon';

const MESSAGE = 'Will be supported in future versions';

function setup() {
  const submit = vi.fn((event: Event) => event.preventDefault());
  const fetchSpy = vi.fn();
  vi.stubGlobal('fetch', fetchSpy);
  render(
    <form ref={(form) => form?.addEventListener('submit', submit)}>
      <ComingSoon>{(trigger) => <button {...trigger}>Sign in</button>}</ComingSoon>
      <a href="#next">Next</a>
    </form>,
  );
  return { user: userEvent.setup(), submit, fetchSpy };
}

test('keyboard use announces the message and sends nothing', async () => {
  const { user, submit, fetchSpy } = setup();
  expect(screen.getByRole('status')).toBeEmptyDOMElement();
  await user.tab();
  await user.keyboard('{Enter}');
  expect(screen.getByRole('status')).toHaveTextContent(MESSAGE);
  expect(submit).not.toHaveBeenCalled();
  expect(fetchSpy).not.toHaveBeenCalled();
  expect(screen.getByRole('button', { name: 'Sign in' })).toHaveFocus();
});

test('Escape, the close button and leaving the control dismiss it', async () => {
  const { user } = setup();
  const open = () => user.click(screen.getByRole('button', { name: 'Sign in' }));
  const dismiss = [
    () => user.keyboard('{Escape}'),
    () => user.click(screen.getByRole('button', { name: 'Dismiss message' })),
    () => user.click(screen.getByRole('link', { name: 'Next' })),
  ];
  for (const action of dismiss) {
    await open();
    expect(screen.getByRole('status')).toHaveTextContent(MESSAGE);
    await action();
    expect(screen.getByRole('status')).toBeEmptyDOMElement();
  }
});

export const WHEN_CONTROL = 'data-when-control';

/** For a control that disappears when it resets the date: the focus must go somewhere useful. */
export const focusWhenControl = () =>
  (
    document.querySelector<HTMLElement>(`[${WHEN_CONTROL}] button`) ??
    document.querySelector<HTMLElement>('main')
  )?.focus();

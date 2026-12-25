import type { MouseEvent } from 'react';

/** A click that stays in this tab, so a link may handle it itself. */
export const isPlainClick = (event: MouseEvent) =>
  event.button === 0 && !event.metaKey && !event.ctrlKey && !event.shiftKey && !event.altKey;

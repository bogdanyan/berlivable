import type { TFunction } from 'i18next';
import type { Filters, Flag } from '../../state/filters';

/** "Open now" is judged at the chosen moment, so its texts change with it. */
export const flagKey = (flag: Flag, at: Filters['at']) =>
  flag === 'openNow' && at !== null ? 'filters:openThen' : `filters:flags.${flag}`;

export const flagLabel = (flag: Flag, at: Filters['at'], t: TFunction): string =>
  t(`${flagKey(flag, at)}.label`);

import { isValidAt } from '../../state/filters';

/** The time on a Berlin clock at this moment, as in the URL: `2027-07-15T14:00`. */
export const berlinTime = (moment: Date): string =>
  new Intl.DateTimeFormat('sv-SE', {
    timeZone: 'Europe/Berlin',
    dateStyle: 'short',
    timeStyle: 'short',
  })
    .format(moment)
    .replace(' ', 'T');

/** `at` is a clock reading without a timezone. UTC serves as a neutral calendar for it. */
const asUtc = (at: string) => new Date(`${at}Z`);

const inJuly = (year: number, weekday: number, time: string) => {
  const day = asUtc(`${year}-07-15T${time}`);
  day.setUTCDate(15 + ((weekday - day.getUTCDay() + 7) % 7));
  return day.toISOString().slice(0, 16);
};

const THURSDAY = 4;

/** The next Thursday from 15 July at 14:00: a working day in every summer season. */
export function nextSummerDay(now: string): string {
  const year = Number(now.slice(0, 4));
  const day = inJuly(year, THURSDAY, '14:00');
  return day >= now ? day : inJuly(year + 1, THURSDAY, '14:00');
}

/**
 * The same weekday and time in July. Hours repeat weekly, so whatever is open then but not at `at`
 * is closed for its season. `null` in July itself.
 */
export const sameTimeInJuly = (at: string): string | null =>
  at.slice(5, 7) === '07'
    ? null
    : inJuly(Number(at.slice(0, 4)), asUtc(at).getUTCDay(), at.slice(11));

export const formatAt = (at: string, language: string, dateStyle: 'full' | 'medium'): string =>
  new Intl.DateTimeFormat(language, { dateStyle, timeStyle: 'short', timeZone: 'UTC' }).format(
    asUtc(at),
  );

export const MIN_DATE = '2020-01-01';
export const MAX_DATE = '2099-12-31';

export const isValidDate = (date: string) =>
  isValidAt(`${date}T00:00`) && date >= MIN_DATE && date <= MAX_DATE;
export const isValidTime = (time: string) => isValidAt(`${MIN_DATE}T${time}`);

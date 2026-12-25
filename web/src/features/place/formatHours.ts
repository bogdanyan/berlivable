const utc = (language: string, options: Intl.DateTimeFormatOptions) =>
  new Intl.DateTimeFormat(language, { ...options, timeZone: 'UTC' });

/** 0 is Sunday. 7 January 2024 was one. */
export const formatWeekday = (day: number, language: string) =>
  utc(language, { weekday: 'long' }).format(Date.UTC(2024, 0, 7 + day));

/** 1 to 12 */
export const formatMonth = (month: number, language: string) =>
  utc(language, { month: 'long' }).format(Date.UTC(2024, month - 1, 1));

/** `HH:MM` */
export const formatTime = (time: string, language: string) =>
  utc(language, { timeStyle: 'short' }).format(new Date(`2024-01-01T${time}Z`));

/** Local time without offset, as in the filter `at`. */
export const formatAt = (at: string, language: string) =>
  utc(language, { dateStyle: 'medium', timeStyle: 'short' }).format(new Date(`${at}Z`));

export const formatRange = (from: string, to: string) => (from === to ? from : `${from} – ${to}`);

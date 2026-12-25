import type { PlaceDetail } from '../../api/client';

export type ScheduleEntry = PlaceDetail['schedule'][number];
type Season = Pick<PlaceDetail, 'season_start_month' | 'season_end_month'>;

/** A moment on the wall clock of the place. */
export interface LocalMoment {
  /** 0 is Sunday. */
  day: number;
  /** 1 to 12 */
  month: number;
  /** `HH:MM`, so that times compare as text. */
  time: string;
}

const DAYS = ['Sun', 'Mon', 'Tue', 'Wed', 'Thu', 'Fri', 'Sat'];

/** `at` is local time already and is used as it is; without it, `now` is read in `timeZone`. */
export function localMoment(at: string | null, now: Date, timeZone: string): LocalMoment {
  if (at) {
    const date = new Date(`${at}Z`);
    return { day: date.getUTCDay(), month: date.getUTCMonth() + 1, time: at.slice(11, 16) };
  }
  const parts = new Intl.DateTimeFormat('en-US', {
    timeZone,
    weekday: 'short',
    month: 'numeric',
    hour: '2-digit',
    minute: '2-digit',
    hourCycle: 'h23',
  }).formatToParts(now);
  const part = (type: Intl.DateTimeFormatPartTypes) =>
    parts.find((entry) => entry.type === type)?.value ?? '';
  return {
    day: DAYS.indexOf(part('weekday')),
    month: Number(part('month')),
    time: `${part('hour')}:${part('minute')}`,
  };
}

/** Both months are inclusive, and a season may wrap the year. */
export function isInSeason(
  { season_start_month: start, season_end_month: end }: Season,
  month: number,
): boolean {
  if (start === null || end === null) return true;
  return start <= end ? start <= month && month <= end : month >= start || month <= end;
}

function isOpenBy(entry: ScheduleEntry, { day, time }: LocalMoment): boolean {
  const { day_of_week, is_24h, open_time, close_time } = entry;
  const overnight = open_time > close_time;
  if (day_of_week === day) {
    if (is_24h) return true;
    return overnight ? time >= open_time : open_time <= time && time < close_time;
  }
  return overnight && day_of_week === (day + 6) % 7 && time < close_time;
}

/**
 * The same rule as `_open_now_expression` in the backend's `utilities.py`: the season first, then
 * the schedule. `null` means the hours are unknown.
 */
export function isOpenAt(
  place: Season & Pick<PlaceDetail, 'schedule'>,
  moment: LocalMoment,
): boolean | null {
  if (!isInSeason(place, moment.month)) return false;
  if (place.schedule.length === 0) return null;
  return place.schedule.some((entry) => isOpenBy(entry, moment));
}

export type Hours = 'closed' | 'allDay' | { open: string; close: string }[];
export interface DayGroup {
  /** First and last weekday, 0 is Sunday. */
  from: number;
  to: number;
  hours: Hours;
}

function hoursOf(entries: ScheduleEntry[]): Hours {
  if (entries.some(({ is_24h }) => is_24h)) return 'allDay';
  const spans: { open: string; close: string }[] = [];
  const sorted = entries
    .filter(({ open_time, close_time }) => open_time !== close_time)
    .sort((a, b) => a.open_time.localeCompare(b.open_time));
  for (const { open_time: open, close_time: close } of sorted) {
    const last = spans.at(-1);
    const sameDay = open < close && last !== undefined && last.open < last.close;
    // The city sometimes lists a day twice; overlapping spans become one.
    if (sameDay && open <= last.close) last.close = close > last.close ? close : last.close;
    else spans.push({ open, close });
  }
  return spans.length > 0 ? spans : 'closed';
}

/** The week from Monday, with neighbouring days of equal hours in one group. */
export function weeklyHours(schedule: readonly ScheduleEntry[]): DayGroup[] {
  const groups: DayGroup[] = [];
  for (const day of [1, 2, 3, 4, 5, 6, 0]) {
    const hours = hoursOf(schedule.filter(({ day_of_week }) => day_of_week === day));
    const last = groups.at(-1);
    if (last && JSON.stringify(last.hours) === JSON.stringify(hours)) last.to = day;
    else groups.push({ from: day, to: day, hours });
  }
  return groups;
}

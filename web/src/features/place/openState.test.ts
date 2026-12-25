import { expect, test } from 'vitest';
import coolroom from '../../test/fixtures/detail-coolroom.json';
import fountain from '../../test/fixtures/detail-fountain.json';
import toilet from '../../test/fixtures/detail-toilet.json';
import { isInSeason, isOpenAt, localMoment, weeklyHours, type ScheduleEntry } from './openState';

const BERLIN = 'Europe/Berlin';
const NOW = new Date('2026-12-25T12:00:00Z');
const at = (value: string) => localMoment(value, NOW, BERLIN);
const season = (start: number | null, end: number | null) => ({
  season_start_month: start,
  season_end_month: end,
});
const hours = (day: number, open: string, close: string): ScheduleEntry => ({
  day_of_week: day,
  is_24h: false,
  open_time: open,
  close_time: close,
});
const allDay = (day: number): ScheduleEntry => ({ ...hours(day, '00:00', '00:00'), is_24h: true });
const place = (schedule: ScheduleEntry[]) => ({ ...season(null, null), schedule });

test('a chosen time is used as it is, now is read in the timezone of the place', () => {
  expect(at('2027-07-18T14:05')).toEqual({ day: 0, month: 7, time: '14:05' });
  // Berlin is already in Friday, January, while UTC is still in Thursday, December.
  const newYear = new Date('2026-12-31T23:30:00Z');
  expect(localMoment(null, newYear, BERLIN)).toEqual({ day: 5, month: 1, time: '00:30' });
  expect(localMoment(null, newYear, 'UTC')).toEqual({ day: 4, month: 12, time: '23:30' });
  // Summer time
  expect(localMoment(null, new Date('2027-07-18T22:00:00Z'), BERLIN)).toEqual({
    day: 1,
    month: 7,
    time: '00:00',
  });
});

test('a season includes both months and may wrap the year', () => {
  const months = (start: number | null, end: number | null) =>
    Array.from({ length: 12 }, (_, index) => index + 1).filter((month) =>
      isInSeason(season(start, end), month),
    );
  expect(months(5, 10)).toEqual([5, 6, 7, 8, 9, 10]);
  expect(months(11, 3)).toEqual([1, 2, 3, 11, 12]);
  expect(months(7, 7)).toEqual([7]);
  expect(months(null, null)).toHaveLength(12);
});

test('the opening minute is open and the closing minute is not', () => {
  const monday = place([hours(1, '09:00', '17:00')]);
  expect(isOpenAt(monday, at('2027-07-19T08:59'))).toBe(false);
  expect(isOpenAt(monday, at('2027-07-19T09:00'))).toBe(true);
  expect(isOpenAt(monday, at('2027-07-19T16:59'))).toBe(true);
  expect(isOpenAt(monday, at('2027-07-19T17:00'))).toBe(false);
  expect(isOpenAt(monday, at('2027-07-20T12:00'))).toBe(false);
});

test('overnight hours reach into the next day, also from Saturday to Sunday', () => {
  const saturday = place([hours(6, '20:00', '02:00')]);
  expect(isOpenAt(saturday, at('2027-07-24T01:00'))).toBe(false);
  expect(isOpenAt(saturday, at('2027-07-24T20:00'))).toBe(true);
  expect(isOpenAt(saturday, at('2027-07-25T01:59'))).toBe(true);
  expect(isOpenAt(saturday, at('2027-07-25T02:00'))).toBe(false);
  expect(isOpenAt(saturday, at('2027-07-25T20:00'))).toBe(false);
});

test('hours until midnight end with the day', () => {
  const friday = place([hours(5, '17:00', '00:00')]);
  expect(isOpenAt(friday, at('2027-07-23T23:59'))).toBe(true);
  expect(isOpenAt(friday, at('2027-07-24T00:00'))).toBe(false);
});

test('a 24 h day covers exactly that day', () => {
  const sunday = place([allDay(0)]);
  expect(isOpenAt(sunday, at('2027-07-18T00:00'))).toBe(true);
  expect(isOpenAt(sunday, at('2027-07-18T23:59'))).toBe(true);
  expect(isOpenAt(sunday, at('2027-07-19T00:00'))).toBe(false);
});

test('no hours are unknown, but closed out of season', () => {
  const summer = { ...season(5, 10), schedule: [] };
  expect(isOpenAt(summer, at('2027-07-18T12:00'))).toBeNull();
  expect(isOpenAt(summer, at('2027-02-18T12:00'))).toBe(false);
  expect(isOpenAt(place([]), at('2027-02-18T12:00'))).toBeNull();
});

test('real places', () => {
  expect(isOpenAt(fountain, at('2027-07-15T03:00'))).toBe(true);
  expect(isOpenAt(fountain, at('2027-02-15T14:00'))).toBe(false);
  expect(isOpenAt(coolroom, at('2027-07-16T15:00'))).toBe(false);
  expect(isOpenAt(coolroom, at('2027-07-15T15:00'))).toBe(true);
  expect(isOpenAt(toilet, at('2027-02-15T19:59'))).toBe(true);
});

test('the week starts on Monday and groups equal neighbours', () => {
  expect(weeklyHours(coolroom.schedule)).toEqual([
    { from: 1, to: 4, hours: [{ open: '09:00', close: '17:00' }] },
    { from: 5, to: 5, hours: [{ open: '09:00', close: '15:00' }] },
    { from: 6, to: 0, hours: 'closed' },
  ]);
  expect(weeklyHours(fountain.schedule)).toEqual([{ from: 1, to: 0, hours: 'allDay' }]);
});

test('overlapping hours of a day become one, separate ones stay', () => {
  const day = (...entries: ScheduleEntry[]) => weeklyHours(entries)[0]?.hours;
  expect(day(hours(1, '10:00', '15:00'), hours(1, '10:00', '18:00'))).toEqual([
    { open: '10:00', close: '18:00' },
  ]);
  expect(day(hours(1, '14:00', '18:00'), hours(1, '08:00', '12:00'))).toEqual([
    { open: '08:00', close: '12:00' },
    { open: '14:00', close: '18:00' },
  ]);
  expect(day(hours(1, '10:00', '16:00'), hours(1, '18:00', '02:00'))).toHaveLength(2);
});

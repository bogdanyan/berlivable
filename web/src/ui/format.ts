/** `129 m` below a kilometre, `1.2 km` above. The unit follows the rounded value. */
export function formatDistance(meters: number, language: string): string {
  const kilometers = Math.round(meters) >= 1000;
  return new Intl.NumberFormat(language, {
    style: 'unit',
    unit: kilometers ? 'kilometer' : 'meter',
    minimumFractionDigits: kilometers ? 1 : 0,
    maximumFractionDigits: kilometers ? 1 : 0,
  }).format(kilometers ? meters / 1000 : meters);
}

/** The Berlin calendar day of an API timestamp. */
export const formatDate = (iso: string, language: string): string =>
  new Intl.DateTimeFormat(language, { dateStyle: 'medium', timeZone: 'Europe/Berlin' }).format(
    new Date(iso),
  );

/** Names, publishers and licences as in `THIRD_PARTY.md`. They stay in the original language. */
export const DATASETS = [
  {
    key: 'berlin_toilets',
    title: 'Öffentliche Toiletten',
    url: 'https://daten.berlin.de/datensaetze/offentliche-toiletten-wfs-ad2c0c24',
  },
  {
    key: 'berlin_fountains',
    title: 'Trinkwasserbrunnen',
    url: 'https://daten.berlin.de/datensaetze/trinkwasserbrunnen-wfs-47dba2c3',
  },
  {
    key: 'berlin_cool_rooms',
    title: 'Kühle Räume (Hitzeschutz)',
    url: 'https://daten.berlin.de/datensaetze/kuhle-raume-hitzeschutz-wfs-89e7079b',
  },
] as const;

export const PUBLISHER = 'Geoportal Berlin';
export const PROVIDER = 'Senatsverwaltung für Stadtentwicklung, Bauen und Wohnen Berlin';

export interface Licence {
  name: string;
  url: string | null;
}

export const DATA_LICENCE: Licence = {
  name: 'DL-DE Zero 2.0',
  url: 'https://www.govdata.de/dl-de/zero-2-0',
};

/** The API writes the licence of a place as `DL-DE/Zero-2.0`. An unknown one is shown as it is. */
export const licenceOf = (name: string): Licence =>
  name === 'DL-DE/Zero-2.0' ? DATA_LICENCE : { name, url: null };

export const MAP_SERVICES: {
  key: string;
  name: string;
  url: string;
  licence: Licence;
  credit: (year: number) => string;
}[] = [
  {
    key: 'basemap',
    name: 'basemap.de Web Vektor',
    url: 'https://basemap.de/web-vektor/',
    licence: { name: 'CC BY 4.0', url: 'https://creativecommons.org/licenses/by/4.0/' },
    credit: (year) => `© GeoBasis-DE / BKG (${year}) CC BY 4.0`,
  },
  {
    key: 'openfreemap',
    name: 'OpenFreeMap',
    url: 'https://openfreemap.org',
    licence: { name: 'ODbL 1.0', url: null },
    credit: () => 'OpenFreeMap © OpenMapTiles, data from OpenStreetMap',
  },
];

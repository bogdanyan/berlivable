import type { ReactNode } from 'react';
import { useTranslation } from 'react-i18next';
import type { BaseMap } from './baseMap';
import styles from './MapSurface.module.css';

const Credit = ({ href, children }: { href: string; children: ReactNode }) => (
  <a href={href} target="_blank" rel="noreferrer">
    {children}
  </a>
);

/** The credits the map services require, worded as in `THIRD_PARTY.md`. Always in view. */
export function Attribution({ base }: { base: BaseMap | null }) {
  const { t } = useTranslation('map');
  if (base === null || base === 'none') return null;
  return (
    <p className={styles.attribution}>
      {base === 'main' ? (
        <>
          © GeoBasis-DE / <Credit href="https://www.bkg.bund.de">BKG</Credit> (
          {new Date().getFullYear()}){' '}
          <Credit href="https://creativecommons.org/licenses/by/4.0/">CC BY 4.0</Credit>
        </>
      ) : (
        <>
          <Credit href="https://openfreemap.org">OpenFreeMap</Credit>{' '}
          <Credit href="https://www.openmaptiles.org/">© OpenMapTiles</Credit>, {t('dataFrom')}{' '}
          <Credit href="https://www.openstreetmap.org/copyright">OpenStreetMap</Credit>
        </>
      )}
    </p>
  );
}

import { lazy, Suspense, useSyncExternalStore } from 'react';
import { useTranslation } from 'react-i18next';
import { usePageTitle } from '../../app/usePageTitle';
import { FLAGS, isSupported, useFilters } from '../../state/filters';
import { TAGS } from '../../state/tags';
import { ComingSoon } from '../../ui/ComingSoon';
import { FilterPill } from '../../ui/FilterPill';
import { Page } from '../../ui/Page';
import { LoadingState } from '../../ui/StateViews';
import { TagToggle } from '../../ui/Tag';
import { PlaceList } from '../home/PlaceList';
import { WhenControl } from '../when/WhenControl';
import { WhenNotice } from '../when/WhenNotice';
import { MapErrorBoundary } from './MapErrorBoundary';
import styles from './MapPage.module.css';
import { flagKey } from './requests';

/** MapLibre is large, so only this page loads it. */
const MapSurface = lazy(() => import('./MapSurface'));

/** The same width as in `MapPage.module.css`. Below it the list would load places unseen. */
const WIDE = '(min-width: 1024px)';
const subscribe = (listener: () => void) => {
  const query = window.matchMedia(WIDE);
  query.addEventListener('change', listener);
  return () => query.removeEventListener('change', listener);
};
const useIsWide = () => useSyncExternalStore(subscribe, () => window.matchMedia(WIDE).matches);

const toggle = <Value extends string>(list: Value[], value: Value): Value[] =>
  list.includes(value) ? list.filter((entry) => entry !== value) : [...list, value];

export function MapPage() {
  const { t } = useTranslation('map');
  const [{ tags, flags, at }, update] = useFilters();
  const wide = useIsWide();
  usePageTitle(t('title'));
  // A tag this app does not know can only come from the address. It must stay visible.
  const names = [...new Set([...TAGS.map(({ name }) => name), ...tags])];

  return (
    <Page title={t('title')} titleStyle="hidden" width="full">
      <div className={styles.layout}>
        <div className={styles.controls}>
          <div
            className={`${styles.row} ${styles.tags}`}
            role="group"
            aria-label={t('filters.tags')}
          >
            {names.map((name) => (
              <TagToggle
                key={name}
                tag={name}
                selected={tags.includes(name)}
                onToggle={() => update({ tags: toggle(tags, name) })}
              />
            ))}
          </div>
          <div className={styles.row}>
            <div className={`${styles.when} ${at ? styles.moment : ''}`}>
              <WhenControl />
            </div>
            <div className={styles.flags} role="group" aria-label={t('filters.more')}>
              {FLAGS.map((flag) =>
                isSupported(flag) ? (
                  <FilterPill
                    key={flag}
                    selected={flags.includes(flag)}
                    onToggle={() => update({ flags: toggle(flags, flag) })}
                  >
                    {t(flagKey(flag, at))}
                  </FilterPill>
                ) : (
                  <ComingSoon key={flag}>
                    {({ onClick }) => (
                      <FilterPill selected={false} onToggle={() => onClick()}>
                        {t(flagKey(flag, at))}
                      </FilterPill>
                    )}
                  </ComingSoon>
                ),
              )}
            </div>
          </div>
          <div className={styles.notice}>
            <WhenNotice />
          </div>
        </div>
        {wide && (
          <section className={styles.list} aria-label={t('list')}>
            <PlaceList />
          </section>
        )}
        <div className={styles.map}>
          <MapErrorBoundary>
            <Suspense fallback={<LoadingState />}>
              <MapSurface />
            </Suspense>
          </MapErrorBoundary>
        </div>
      </div>
    </Page>
  );
}

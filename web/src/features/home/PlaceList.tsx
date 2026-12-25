import { useInfiniteQuery, useQuery } from '@tanstack/react-query';
import { useEffect, useId, useRef, useState } from 'react';
import { useTranslation } from 'react-i18next';
import { ApiError } from '../../api/client';
import { serializeFilters, useFilters } from '../../state/filters';
import { useLocationState } from '../../state/location';
import { SecondaryButton } from '../../ui/Button';
import { PlaceListTile } from '../../ui/PlaceListTile';
import { SectionHeader } from '../../ui/SectionHeader';
import { ErrorState, LoadingState, Notice } from '../../ui/StateViews';
import { berlinTime, sameTimeInJuly } from '../when/berlinTime';
import { WhenDialog } from '../when/WhenDialog';
import { NoPlaces } from './NoPlaces';
import { countQuery, placesQuery } from './queries';
import styles from './PlaceList.module.css';

const QUARTER_MS = 15 * 60_000;

const RetryButton = ({ onClick }: { onClick: () => void }) => {
  const { t } = useTranslation('common');
  return (
    <SecondaryButton inline compact icon="refresh" onClick={onClick}>
      {t('retry')}
    </SecondaryButton>
  );
};

/**
 * The places for the filters in the URL, with paging and the loading, error and empty states. Used
 * on Home and beside the map.
 */
export function PlaceList() {
  const { t, i18n } = useTranslation('home');
  const [filters, setFilters] = useFilters();
  const { position } = useLocationState();
  const [picking, setPicking] = useState(false);
  const section = useRef<HTMLElement>(null);
  const items = useRef<HTMLUListElement>(null);
  const firstNew = useRef<number | null>(null);
  const titleId = useId();

  const list = useInfiniteQuery(placesQuery(filters, position));
  const { data, isPlaceholderData: outdated } = list;
  const total = data?.pages.at(-1)?.total ?? 0;
  // A place can move to the next page while the pages load.
  const places = [
    ...new Map(data?.pages.flatMap((page) => page.features).map((place) => [place.id, place])),
  ].map(([, place]) => place);

  // Whole quarters of an hour, so that the count is not requested again with every page.
  const answeredAt = Math.floor(list.dataUpdatedAt / QUARTER_MS) * QUARTER_MS;
  const judgedAt = filters.at ?? berlinTime(new Date(answeredAt));
  const july = filters.flags.includes('openNow') ? sameTimeInJuly(judgedAt) : null;
  const inJuly = useQuery({
    ...countQuery({ ...filters, at: july }),
    enabled: july !== null && data !== undefined && !outdated,
  });
  const outOfSeason = july === null || outdated ? 0 : Math.max(0, (inJuly.data ?? 0) - total);

  const number = (value: number) => new Intl.NumberFormat(i18n.language).format(value);
  const errorText =
    list.error instanceof ApiError && list.error.status === 429 ? t('tooMany') : t('error');

  /** For a control that disappears when used, so that the keyboard focus stays in the list. */
  const keepFocus = () => section.current?.focus({ preventScroll: true });
  const retry = (again: () => Promise<unknown>) => {
    keepFocus();
    void again();
  };

  const count = places.length;
  useEffect(() => {
    if (firstNew.current === null || count <= firstNew.current) return;
    const link = items.current?.children[firstNew.current]?.querySelector('a');
    firstNew.current = null;
    // The button stood here, and is gone after the last page. Focus moved elsewhere stays there.
    const active = document.activeElement;
    if (active === document.body || section.current?.contains(active)) link?.focus();
  }, [count]);

  const search = serializeFilters(filters).toString();
  const chooseDate = (
    <SecondaryButton inline compact onClick={() => setPicking(true)}>
      {t('season.choose')}
    </SecondaryButton>
  );
  return (
    <section ref={section} tabIndex={-1} aria-labelledby={titleId} className={styles.section}>
      <SectionHeader
        id={titleId}
        trailing={
          <p role="status" className={styles.total}>
            {data &&
              (outdated ? t('updating') : t('total', { count: total, number: number(total) }))}
          </p>
        }
      >
        {t('results')}
      </SectionHeader>

      {list.isRefetchError && (
        <Notice tone="error" action={<RetryButton onClick={() => retry(list.refetch)} />}>
          {errorText} {t('older')}
        </Notice>
      )}
      {outOfSeason > 0 && total > 0 && (
        <Notice icon="sun" action={chooseDate}>
          {t('season.more', { count: outOfSeason, number: number(outOfSeason) })}
        </Notice>
      )}

      {list.isPending && <LoadingState />}
      {list.isLoadingError && (
        <ErrorState message={errorText} onRetry={() => retry(list.refetch)} />
      )}
      {data && total === 0 && !outdated && (
        <NoPlaces
          filters={filters}
          onChange={(patch) => {
            keepFocus();
            setFilters(patch);
          }}
          season={
            outOfSeason > 0 && (
              <>
                <p>{t('season.all', { count: outOfSeason, number: number(outOfSeason) })}</p>
                {chooseDate}
              </>
            )
          }
        />
      )}

      {places.length > 0 && (
        <ul ref={items} role="list" className={styles.places} aria-busy={outdated}>
          {places.map(({ id, properties }) => (
            <li key={id}>
              <PlaceListTile
                to={{ pathname: `/places/${id}`, search }}
                name={properties.name}
                tags={properties.tags}
                distanceMeters={position ? properties.distance_meters : null}
                openNow={properties.is_open_now ?? null}
                updatedAt={properties.updated_at}
              />
            </li>
          ))}
        </ul>
      )}

      {list.isFetchNextPageError && (
        <Notice tone="error" action={<RetryButton onClick={() => retry(list.fetchNextPage)} />}>
          {t('moreError')}
        </Notice>
      )}
      {list.hasNextPage && !outdated && (
        <div className={styles.more}>
          <p>{t('shown', { shown: number(count), total: number(total) })}</p>
          {!list.isFetchNextPageError && (
            <SecondaryButton
              loading={list.isFetchingNextPage}
              onClick={(event) => {
                // Safari does not focus a clicked button. Then there is no focus to keep.
                const focused = document.activeElement === event.currentTarget;
                firstNew.current = focused ? count : null;
                void list.fetchNextPage();
              }}
            >
              {t('more')}
            </SecondaryButton>
          )}
        </div>
      )}

      {picking && (
        <WhenDialog
          onClose={(changed) => {
            setPicking(false);
            if (changed) keepFocus();
          }}
        />
      )}
    </section>
  );
}

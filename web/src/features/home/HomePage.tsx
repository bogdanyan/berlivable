import { useTranslation } from 'react-i18next';
import { usePageTitle } from '../../app/usePageTitle';
import { effectiveSort, serializeFilters, useFilters } from '../../state/filters';
import { isApproximate, useLocationState } from '../../state/location';
import { Page } from '../../ui/Page';
import { RowButton, RowControls, RowSelect } from '../../ui/RowControls';
import { Notice } from '../../ui/StateViews';
import { WhenControl } from '../when/WhenControl';
import { WhenNotice } from '../when/WhenNotice';
import { CategoryFilter } from './CategoryFilter';
import { LocationControl } from './LocationControl';
import { PlaceList } from './PlaceList';
import styles from './HomePage.module.css';

export function HomePage() {
  const { t } = useTranslation('home');
  usePageTitle(t('title'));
  const [filters, setFilters] = useFilters();
  const location = useLocationState();
  const { status, position } = location;
  const active = filters.flags.length;

  return (
    <Page title={t('title')} titleStyle="display">
      <CategoryFilter />
      <div className={styles.section}>
        <RowControls>
          <WhenControl />
          <LocationControl />
        </RowControls>
        <RowControls>
          <RowSelect
            icon="sort"
            label={t('sort.label')}
            options={[
              {
                value: 'distance',
                label: t(position ? 'sort.distance' : 'sort.distanceOff'),
                disabled: !position,
              },
              { value: 'rating', label: t('sort.rating') },
            ]}
            value={effectiveSort(filters.sort, position)}
            onChange={(sort) => setFilters({ sort })}
          />
          <RowButton
            icon="filters"
            accent={active > 0}
            to={{ pathname: '/filters', search: serializeFilters(filters).toString() }}
          >
            {t('filters', { count: active })}
          </RowButton>
        </RowControls>
        {/* Always there: screen readers announce changes only in a region they already know. */}
        <div role="status">
          {(status === 'denied' || status === 'unavailable') && (
            <Notice icon="pinOff">{t(`location.${status}`)}</Notice>
          )}
          {isApproximate(location) && <Notice icon="locate">{t('location.approximate')}</Notice>}
        </div>
        <WhenNotice />
      </div>
      <PlaceList />
    </Page>
  );
}

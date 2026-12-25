import type { ReactNode } from 'react';
import { useTranslation } from 'react-i18next';
import { DEFAULT_FILTERS, type Filters } from '../../state/filters';
import { tagLabel } from '../../state/tags';
import { SecondaryButton } from '../../ui/Button';
import { EmptyState, LoadingState } from '../../ui/StateViews';
import { flagLabel } from '../filters/flagTexts';
import { useTagsWithoutPlaces } from './queries';
import styles from './PlaceList.module.css';

interface Props {
  filters: Filters;
  onChange: (patch: Partial<Filters>) => void;
  /** Set when places are only closed for their season. */
  season: ReactNode;
}

/** Why the list is empty: no open data, the season, or filters. Each filter can be removed. */
export function NoPlaces({ filters: { tags, flags, at }, onChange, season }: Props) {
  const { t } = useTranslation('home');
  const withoutPlaces = useTagsWithoutPlaces(tags);
  if (withoutPlaces.isLoading) return <LoadingState />;

  const active = [
    ...tags.map((tag) => ({
      key: `tag-${tag}`,
      label: tagLabel(tag, t),
      patch: { tags: tags.filter((other) => other !== tag) },
    })),
    ...flags.map((flag) => ({
      key: `flag-${flag}`,
      label: flagLabel(flag, at, t),
      patch: { flags: flags.filter((other) => other !== flag) },
    })),
  ];
  const noData = withoutPlaces.names.map((tag) => tagLabel(tag, t));

  if (active.length === 0) return <EmptyState message={t('empty.nothing')} />;
  return (
    <EmptyState
      icon={noData.length > 0 ? 'database' : 'searchOff'}
      message={
        noData.length > 0
          ? `${t('common:noData')}: ${noData.join(', ')}`
          : t('empty.filtered', { filters: active.map(({ label }) => label).join(', ') })
      }
    >
      {noData.length === 0 && (
        <>
          {season}
          {tags.length > 1 && <p>{t('empty.allTags')}</p>}
          {flags.includes('openNow') && <p>{t('empty.unknownHours')}</p>}
        </>
      )}
      <ul role="list" className={styles.filters} aria-label={t('empty.loosen')}>
        {active.map(({ key, label, patch }) => (
          <li key={key}>
            <SecondaryButton inline compact icon="close" onClick={() => onChange(patch)}>
              <span className="visually-hidden">{t('empty.remove')}:</span> {label}
            </SecondaryButton>
          </li>
        ))}
        {active.length > 1 && (
          <li>
            <SecondaryButton
              inline
              compact
              onClick={() => onChange({ tags: DEFAULT_FILTERS.tags, flags: [] })}
            >
              {t('empty.removeAll')}
            </SecondaryButton>
          </li>
        )}
      </ul>
    </EmptyState>
  );
}

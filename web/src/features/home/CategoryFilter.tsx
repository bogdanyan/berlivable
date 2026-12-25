import { useQuery } from '@tanstack/react-query';
import { useId } from 'react';
import { useTranslation } from 'react-i18next';
import { getTags } from '../../api/client';
import { useFilters } from '../../state/filters';
import { TAGS } from '../../state/tags';
import { SecondaryButton } from '../../ui/Button';
import { SectionHeader } from '../../ui/SectionHeader';
import { Notice } from '../../ui/StateViews';
import { CategoryGrid, CategoryTile } from '../../ui/Tag';
import { useTagsWithoutPlaces } from './queries';
import styles from './HomePage.module.css';

const KNOWN = TAGS.map(({ name }) => name);

/** The tags of the API as filters. Until it answers, the tags this app knows stand in. */
export function CategoryFilter() {
  const { t } = useTranslation('home');
  const titleId = useId();
  const [{ tags: selected }, setFilters] = useFilters();
  const tags = useQuery({
    queryKey: ['tags'],
    queryFn: ({ signal }) => getTags(signal),
    networkMode: 'always',
    refetchOnReconnect: true,
  });
  const offered = tags.data?.map(({ name }) => name) ?? KNOWN;
  // A selected tag always has a tile, so that it can be switched off again.
  const names = [
    ...KNOWN.filter((name) => offered.includes(name) || selected.includes(name)),
    ...new Set([...offered, ...selected].filter((name) => !KNOWN.includes(name))),
  ];
  const withoutPlaces = useTagsWithoutPlaces(names, tags.isSuccess);

  return (
    <section aria-labelledby={titleId} className={styles.section}>
      <SectionHeader id={titleId}>{t('categories')}</SectionHeader>
      {tags.isError && (
        <Notice
          tone="error"
          action={
            <SecondaryButton inline compact icon="refresh" onClick={() => void tags.refetch()}>
              {t('common:retry')}
            </SecondaryButton>
          }
        >
          {t('categoriesError')}
        </Notice>
      )}
      <CategoryGrid>
        {names.map((name) => (
          <CategoryTile
            key={name}
            tag={name}
            note={withoutPlaces.names.includes(name) ? t('common:noData') : undefined}
            selected={selected.includes(name)}
            onToggle={() =>
              setFilters({
                tags: selected.includes(name)
                  ? selected.filter((other) => other !== name)
                  : [...selected, name],
              })
            }
          />
        ))}
      </CategoryGrid>
    </section>
  );
}

import { useTranslation } from 'react-i18next';
import type { To } from 'react-router';
import { useFilters } from '../state/filters';
import { Card } from './Card';
import { formatDate, formatDistance } from './format';
import { TagIconTile } from './Tag';
import styles from './PlaceListTile.module.css';

const MAX_TAGS = 4;

interface Props {
  to: To;
  name: string;
  tags: readonly string[];
  /** Leave out or `null` without a location. */
  distanceMeters?: number | null;
  /** `null` means the hours are unknown. */
  openNow: boolean | null;
  /** API timestamp of the last change. */
  updatedAt?: string;
  /** For a tile that floats over the map. */
  elevated?: boolean;
}

/** A place in a list, or the preview of the place selected on the map. */
export function PlaceListTile({
  to,
  name,
  tags,
  distanceMeters,
  openNow,
  updatedAt,
  elevated,
}: Props) {
  const { t, i18n } = useTranslation('common');
  const [{ at }] = useFilters();
  const more = tags.length - MAX_TAGS;
  const open = openNow === null ? 'unknown' : openNow ? 'yes' : 'no';
  return (
    <Card to={to} padding="none" elevated={elevated}>
      <span className={styles.tile}>
        <span className={styles.line}>
          {/* Dataset text stays in German. */}
          <span className={styles.name} lang="de">
            {name}
          </span>{' '}
          {typeof distanceMeters === 'number' && (
            <span className={styles.distance}>{formatDistance(distanceMeters, i18n.language)}</span>
          )}
        </span>
        <span className={styles.line}>
          <span className={styles.tags}>
            {tags.slice(0, MAX_TAGS).map((tag) => (
              <TagIconTile key={tag} tag={tag} size="sm" />
            ))}
            {more > 0 && (
              <span className={styles.more}>
                <span aria-hidden="true">+{more}</span>
                <span className="visually-hidden">{t('moreTags', { number: more })}</span>
              </span>
            )}
          </span>{' '}
          <span className={`${styles.open} ${styles[open]}`}>
            {/* At a chosen date and time, "now" would be wrong. */}
            {t(openNow && at ? 'open.then' : `open.${open}`)}
          </span>
        </span>
        {updatedAt && (
          <span className={styles.updated}>
            {t('updated', { date: formatDate(updatedAt, i18n.language) })}
          </span>
        )}
      </span>
    </Card>
  );
}

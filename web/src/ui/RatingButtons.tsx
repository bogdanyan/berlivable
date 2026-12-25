import { useTranslation } from 'react-i18next';
import { ComingSoon } from './ComingSoon';
import { Icon } from './Icon';
import styles from './RatingButtons.module.css';

/** Shows the counts. Voting is not supported yet, so a click only says so. */
export function RatingButtons({ likes, dislikes }: { likes: number; dislikes: number }) {
  const { t, i18n } = useTranslation('common');
  const format = (value: number) => new Intl.NumberFormat(i18n.language).format(value);
  return (
    <div className={styles.buttons}>
      {(
        [
          ['like', 'thumbUp', likes],
          ['dislike', 'thumbDown', dislikes],
        ] as const
      ).map(([kind, icon, value]) => (
        <ComingSoon key={kind}>
          {(trigger) => (
            <button
              {...trigger}
              className={styles.button}
              aria-label={t(`rating.${kind}`, { number: format(value) })}
            >
              <Icon name={icon} />
              {format(value)}
            </button>
          )}
        </ComingSoon>
      ))}
    </div>
  );
}

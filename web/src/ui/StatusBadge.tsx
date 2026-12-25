import { useTranslation } from 'react-i18next';
import styles from './StatusBadge.module.css';

export const STATUSES = ['approved', 'inReview', 'pending', 'rejected'] as const;

/** The review status of a suggestion. For facts about a place use `InfoChip`. */
export function StatusBadge({ status }: { status: (typeof STATUSES)[number] }) {
  const { t } = useTranslation('common');
  return <span className={`${styles.badge} ${styles[status]}`}>{t(`status.${status}`)}</span>;
}

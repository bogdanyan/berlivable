import type { ReactNode } from 'react';
import { useTranslation } from 'react-i18next';
import { SecondaryButton } from './Button';
import { Icon, type IconName } from './Icon';
import { Spinner } from './Spinner';
import styles from './StateViews.module.css';

/** While the first answer is on its way. */
export function LoadingState({ message }: { message?: ReactNode }) {
  const { t } = useTranslation('common');
  return (
    <div role="status" className={`${styles.state} ${styles.loading}`}>
      <Spinner />
      <p>{message ?? t('loading')}</p>
    </div>
  );
}

interface ErrorProps {
  message: ReactNode;
  onRetry?: () => void;
  icon?: IconName;
}

/** A request failed and there is nothing to show. With older results on screen use `Notice`. */
export function ErrorState({ message, onRetry, icon = 'cloudOff' }: ErrorProps) {
  const { t } = useTranslation('common');
  return (
    <div role="alert" className={`${styles.state} ${styles.error}`}>
      <Icon name={icon} size={48} />
      <p>{message}</p>
      {onRetry && (
        <SecondaryButton icon="refresh" inline onClick={onRetry}>
          {t('retry')}
        </SecondaryButton>
      )}
    </div>
  );
}

interface EmptyProps {
  message: ReactNode;
  icon?: IconName;
  /** A way out, such as a button that clears the filters. */
  children?: ReactNode;
}

/** The request worked and found nothing. */
export const EmptyState = ({ message, icon = 'inbox', children }: EmptyProps) => (
  <div className={`${styles.state} ${styles.empty}`}>
    <Icon name={icon} size={48} />
    <p>{message}</p>
    {children}
  </div>
);

interface NoticeProps {
  children: ReactNode;
  tone?: 'info' | 'error';
  icon?: IconName;
  /** An `inline` `SecondaryButton`. */
  action?: ReactNode;
}

/** A message above content that stays on screen: a chosen date, or older results after an error. */
export const Notice = ({
  children,
  tone = 'info',
  icon = tone === 'error' ? 'cloudOff' : 'info',
  action,
}: NoticeProps) => (
  <div role={tone === 'error' ? 'alert' : undefined} className={`${styles.notice} ${styles[tone]}`}>
    <Icon name={icon} />
    <div className={styles.noticeText}>{children}</div>
    {action}
  </div>
);

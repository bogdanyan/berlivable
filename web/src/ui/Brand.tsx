import { useTranslation } from 'react-i18next';
import { Link, type To } from 'react-router';
import logoMark from './brand/logo-mark.png';
import { Icon } from './Icon';
import styles from './Brand.module.css';

/** The logo next to the name. `lg` is for the onboarding art. */
export const BrandWordmark = ({ size = 'md' }: { size?: 'sm' | 'md' | 'lg' }) => (
  <span className={`${styles.wordmark} ${styles[size]}`}>
    <img src={logoMark} alt="" width={140} height={168} />
    Berlivable
  </span>
);

/** The brand as a link to the start page, with the city beside it. */
export function BrandHeader({ to }: { to: To }) {
  const { t } = useTranslation('common');
  return (
    <div className={styles.header}>
      <Link to={to} className={styles.home}>
        <BrandWordmark />
      </Link>
      <span className={styles.city}>
        <Icon name="pin" />
        {t('city')}
      </span>
    </div>
  );
}

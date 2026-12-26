import { useTranslation } from 'react-i18next';
import styles from './Version.module.css';

const VERSION = import.meta.env.VITE_VERSION as string;
const RELEASES = 'https://github.com/bogdanyan/berlivable/releases/tag/v';

/** The release that is running, linked to its notes. `vite.config.ts` finds out which one it is. */
export function Version() {
  const { t } = useTranslation('common');
  const text = t('version', { version: VERSION });
  // Anything else is `dev` or a commit, which has no release.
  if (!/^\d+\./.test(VERSION)) return <span className={styles.version}>{text}</span>;
  return (
    <a
      href={RELEASES + VERSION}
      target="_blank"
      rel="noopener noreferrer"
      className={styles.version}
    >
      {text}
      <span className="visually-hidden">{t('newTab')}</span>
    </a>
  );
}

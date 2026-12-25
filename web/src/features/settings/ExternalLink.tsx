import type { ReactNode } from 'react';
import { useTranslation } from 'react-i18next';
import { Icon } from '../../ui/Icon';
import styles from './Info.module.css';
import type { Licence } from './sources';

/** A link to another site, in a new tab. */
export function ExternalLink({
  href,
  lang,
  children,
}: {
  href: string;
  lang?: string;
  children: ReactNode;
}) {
  const { t } = useTranslation('settings');
  return (
    <a href={href} target="_blank" rel="noopener noreferrer" className={styles.link}>
      <span lang={lang}>{children}</span>
      <Icon name="external" size={14} />
      <span className="visually-hidden">{t('newTab')}</span>
    </a>
  );
}

export const LicenceName = ({ licence: { name, url } }: { licence: Licence }) =>
  url ? <ExternalLink href={url}>{name}</ExternalLink> : name;

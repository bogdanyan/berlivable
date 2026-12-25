import type { ReactNode } from 'react';
import { useTranslation } from 'react-i18next';
import { Link, useNavigate } from 'react-router';
import { serializeFilters, useFilters } from '../state/filters';
import { ButtonRow } from './Button';
import { Icon } from './Icon';
import { isPlainClick } from './link';
import styles from './Page.module.css';

interface PageProps {
  title: string;
  subtitle?: ReactNode;
  /** `display` for Home, `hidden` for a page that needs no visible title, such as the map. */
  titleStyle?: 'title' | 'display' | 'hidden';
  /** `full` removes the side margins and the width limit, for the map. */
  width?: 'text' | 'full';
  children?: ReactNode;
}

/** The content of a main destination. The shell brings the navigation and `<main>`. */
export const Page = ({
  title,
  subtitle,
  titleStyle = 'title',
  width = 'text',
  children,
}: PageProps) => (
  <div className={`${styles.page} ${styles[width]}`}>
    <div className={titleStyle === 'hidden' ? 'visually-hidden' : styles.heading}>
      <h1 className={styles[titleStyle]}>{title}</h1>
      {subtitle && <p className={styles[`${titleStyle}Subtitle`]}>{subtitle}</p>}
    </div>
    {children}
  </div>
);

interface DetailProps {
  title: string;
  /** For a title that is dataset text and stays in German. */
  titleLang?: string;
  children?: ReactNode;
  /** Buttons that stay in view at the bottom, such as "Apply". Put the main one first. */
  actions?: ReactNode;
}

/** React Router numbers the entries of this visit; the first one is 0. */
export const cameFromInside = () =>
  ((window.history.state as { idx?: number } | null)?.idx ?? 0) > 0;

/**
 * A page opened from a main destination. Its route needs `handle: { detail: true }`, which hides
 * the bottom navigation. *Back* returns to the previous page, or to Home with the current filters
 * when the page was opened by a link.
 */
export function DetailScaffold({ title, titleLang, children, actions }: DetailProps) {
  const { t } = useTranslation('common');
  const navigate = useNavigate();
  const [filters] = useFilters();
  return (
    <div className={`${styles.page} ${styles.detail}`}>
      <div className={styles.bar}>
        <Link
          to={{ pathname: '/', search: serializeFilters(filters).toString() }}
          className={styles.back}
          aria-label={t('back')}
          title={t('back')}
          onClick={(event) => {
            if (!isPlainClick(event) || !cameFromInside()) return;
            event.preventDefault();
            void navigate(-1);
          }}
        >
          <Icon name="chevronLeft" size={22} />
        </Link>
        <h1 className={styles.title} lang={titleLang}>
          {title}
        </h1>
      </div>
      <div className={styles.body}>{children}</div>
      {actions && (
        <div className={styles.actions}>
          <ButtonRow stacked>{actions}</ButtonRow>
        </div>
      )}
    </div>
  );
}

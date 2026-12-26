import { useEffect, useRef, type MouseEvent } from 'react';
import { useTranslation } from 'react-i18next';
import {
  Link,
  NavLink,
  Outlet,
  ScrollRestoration,
  useLocation,
  useMatches,
  type Location,
} from 'react-router';
import { serializeFilters, useFilters } from '../state/filters';
import { BrandHeader, BrandWordmark } from '../ui/Brand';
import { Icon, type IconName } from '../ui/Icon';
import { isPlainClick } from '../ui/link';
import { ToastProvider } from '../ui/Toast';
import { Version } from '../ui/Version';
import styles from './AppShell.module.css';

/** `detail`: opened from a main destination, so the bottom navigation gives way. */
export interface RouteHandle {
  detail?: boolean;
}

const DESTINATIONS: { path: string; key: string; icon: IconName; activeIcon: IconName }[] = [
  { path: '/', key: 'nav.home', icon: 'home', activeIcon: 'homeFilled' },
  { path: '/map', key: 'nav.map', icon: 'map', activeIcon: 'mapFilled' },
  { path: '/suggest', key: 'nav.suggest', icon: 'suggest', activeIcon: 'suggestFilled' },
  { path: '/settings', key: 'nav.settings', icon: 'settings', activeIcon: 'settingsFilled' },
];
const MAIN_ID = 'main';
const PATHS = DESTINATIONS.map(({ path }) => path);

/**
 * A main destination keeps its scroll position, also when only its filters change. Every other page
 * starts at the top, except when returning to it.
 */
const scrollKey = ({ pathname, key }: Location) => (PATHS.includes(pathname) ? pathname : key);

/** After a page change, moves the focus to the new title so that screen readers read it. */
function useFocusOnNavigation() {
  const { pathname } = useLocation();
  const previous = useRef(pathname);
  useEffect(() => {
    if (previous.current === pathname) return;
    previous.current = pathname;
    const main = document.getElementById(MAIN_ID);
    const target = main?.querySelector('h1') ?? main;
    if (!target) return;
    target.tabIndex = -1;
    target.focus({ preventScroll: true });
  }, [pathname]);
}

export function AppShell() {
  const { t } = useTranslation('common');
  const [filters] = useFilters();
  const detail = useMatches().some(({ handle }) => (handle as RouteHandle | undefined)?.detail);
  useFocusOnNavigation();

  // Every link carries the filters, so they survive a detour over Suggest or Settings.
  const search = serializeFilters(filters).toString();
  const home = { pathname: '/', search };

  const skip = (event: MouseEvent) => {
    event.preventDefault();
    document.getElementById(MAIN_ID)?.focus();
  };

  return (
    <div className={`${styles.shell} ${detail ? styles.detail : ''}`}>
      <ToastProvider>
        <a href={`#${MAIN_ID}`} className={styles.skip} onClick={skip}>
          {t('skipToContent')}
        </a>
        {!detail && (
          <header className={styles.header}>
            <BrandHeader to={home} />
          </header>
        )}
        <div className={styles.navFrame}>
          <header className={styles.sideHeader}>
            <Link to={home} className={styles.brand}>
              <BrandWordmark />
            </Link>
          </header>
          <nav aria-label={t('nav.label')}>
            <ul className={styles.nav}>
              {DESTINATIONS.map(({ path, key, icon, activeIcon }) => (
                <li key={path}>
                  <NavLink
                    end
                    to={{ pathname: path, search }}
                    className={styles.link}
                    onClick={(event) => {
                      if (!isPlainClick(event) || !event.currentTarget.ariaCurrent) return;
                      event.preventDefault();
                      window.scrollTo({ top: 0 });
                    }}
                  >
                    {({ isActive }) => (
                      <>
                        <Icon name={isActive ? activeIcon : icon} size={24} />
                        <span>{t(key)}</span>
                      </>
                    )}
                  </NavLink>
                </li>
              ))}
            </ul>
          </nav>
          <div className={styles.version}>
            <Version />
          </div>
        </div>
        <main id={MAIN_ID} tabIndex={-1} className={styles.main}>
          <Outlet />
        </main>
        <ScrollRestoration getKey={scrollKey} />
      </ToastProvider>
    </div>
  );
}

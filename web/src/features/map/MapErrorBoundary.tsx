import { Component, type ReactNode } from 'react';
import { useTranslation } from 'react-i18next';
import { serializeFilters, useFilters } from '../../state/filters';
import { SecondaryButton } from '../../ui/Button';
import { ErrorState } from '../../ui/StateViews';
import styles from './MapPage.module.css';

function MapUnavailable() {
  const { t } = useTranslation('map');
  const [filters] = useFilters();
  return (
    <div className={styles.unavailable}>
      {/* A failed import is remembered until the page is loaded again. */}
      <ErrorState message={t('unavailable')} onRetry={() => window.location.reload()} />
      <SecondaryButton inline to={{ pathname: '/', search: serializeFilters(filters).toString() }}>
        {t('toList')}
      </SecondaryButton>
    </div>
  );
}

/** Catches a map that does not download, and a browser without WebGL. */
export class MapErrorBoundary extends Component<{ children: ReactNode }, { failed: boolean }> {
  override state = { failed: false };

  static getDerivedStateFromError() {
    return { failed: true };
  }

  override render() {
    return this.state.failed ? <MapUnavailable /> : this.props.children;
  }
}

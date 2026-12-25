import { useTranslation } from 'react-i18next';
import { usePageTitle } from '../../app/usePageTitle';

export function MapPage() {
  const { t } = useTranslation('map');
  usePageTitle(t('title'));
  return (
    <main>
      <h1>{t('title')}</h1>
    </main>
  );
}

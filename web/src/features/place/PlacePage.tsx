import { useTranslation } from 'react-i18next';
import { usePageTitle } from '../../app/usePageTitle';

export function PlacePage() {
  const { t } = useTranslation('place');
  usePageTitle(t('title'));
  return (
    <main>
      <h1>{t('title')}</h1>
    </main>
  );
}

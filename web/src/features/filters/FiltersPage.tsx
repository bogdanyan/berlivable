import { useTranslation } from 'react-i18next';
import { usePageTitle } from '../../app/usePageTitle';

export function FiltersPage() {
  const { t } = useTranslation('filters');
  usePageTitle(t('title'));
  return (
    <main>
      <h1>{t('title')}</h1>
    </main>
  );
}

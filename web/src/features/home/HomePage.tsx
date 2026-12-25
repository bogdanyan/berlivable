import { useTranslation } from 'react-i18next';
import { usePageTitle } from '../../app/usePageTitle';

export function HomePage() {
  const { t } = useTranslation('home');
  usePageTitle(t('title'));
  return (
    <main>
      <h1>{t('title')}</h1>
    </main>
  );
}

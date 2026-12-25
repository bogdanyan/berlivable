import { useTranslation } from 'react-i18next';
import { usePageTitle } from '../../app/usePageTitle';

export function SettingsPage() {
  const { t } = useTranslation('settings');
  usePageTitle(t('title'));
  return (
    <main>
      <h1>{t('title')}</h1>
    </main>
  );
}

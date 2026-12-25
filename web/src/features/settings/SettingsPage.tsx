import { useTranslation } from 'react-i18next';
import { usePageTitle } from '../../app/usePageTitle';
import { Page } from '../../ui/Page';

export function SettingsPage() {
  const { t } = useTranslation('settings');
  usePageTitle(t('title'));
  return <Page title={t('title')} />;
}

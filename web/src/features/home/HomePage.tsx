import { useTranslation } from 'react-i18next';
import { usePageTitle } from '../../app/usePageTitle';
import { Page } from '../../ui/Page';

export function HomePage() {
  const { t } = useTranslation('home');
  usePageTitle(t('title'));
  return <Page title={t('title')} />;
}

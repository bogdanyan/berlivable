import { useTranslation } from 'react-i18next';
import { usePageTitle } from '../../app/usePageTitle';
import { DetailScaffold } from '../../ui/Page';

export function DataSourcesPage() {
  const { t } = useTranslation('settings');
  usePageTitle(t('dataSources.title'));
  return <DetailScaffold title={t('dataSources.title')} />;
}

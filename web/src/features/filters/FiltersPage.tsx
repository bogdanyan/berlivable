import { useTranslation } from 'react-i18next';
import { usePageTitle } from '../../app/usePageTitle';
import { DetailScaffold } from '../../ui/Page';

export function FiltersPage() {
  const { t } = useTranslation('filters');
  usePageTitle(t('title'));
  return <DetailScaffold title={t('title')} />;
}

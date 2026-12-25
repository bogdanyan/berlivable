import { useTranslation } from 'react-i18next';
import { usePageTitle } from '../../app/usePageTitle';
import { DetailScaffold } from '../../ui/Page';

export function PlacePage() {
  const { t } = useTranslation('place');
  usePageTitle(t('title'));
  return <DetailScaffold title={t('title')} />;
}

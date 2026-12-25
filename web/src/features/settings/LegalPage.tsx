import { useTranslation } from 'react-i18next';
import { usePageTitle } from '../../app/usePageTitle';
import { DetailScaffold } from '../../ui/Page';

export function LegalPage() {
  const { t } = useTranslation('settings');
  usePageTitle(t('legal.title'));
  return <DetailScaffold title={t('legal.title')} />;
}

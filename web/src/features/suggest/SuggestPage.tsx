import { useTranslation } from 'react-i18next';
import { usePageTitle } from '../../app/usePageTitle';
import { Page } from '../../ui/Page';

export function SuggestPage() {
  const { t } = useTranslation('suggest');
  usePageTitle(t('title'));
  return <Page title={t('title')} />;
}

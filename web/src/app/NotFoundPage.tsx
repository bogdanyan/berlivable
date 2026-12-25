import { useTranslation } from 'react-i18next';
import { SecondaryButton } from '../ui/Button';
import { Page } from '../ui/Page';
import { usePageTitle } from './usePageTitle';

export function NotFoundPage() {
  const { t } = useTranslation('common');
  usePageTitle(t('notFound.title'));
  return (
    <Page title={t('notFound.title')}>
      <SecondaryButton to="/" icon="home" inline>
        {t('notFound.home')}
      </SecondaryButton>
    </Page>
  );
}

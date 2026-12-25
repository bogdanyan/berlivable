import { useTranslation } from 'react-i18next';
import { ButtonRow, PrimaryButton, SecondaryButton } from '../ui/Button';
import { Page } from '../ui/Page';
import { usePageTitle } from './usePageTitle';

/** Replaces a page that failed to render. The link home drops an address that may be the cause. */
export function ErrorPage() {
  const { t } = useTranslation('common');
  usePageTitle(t('crash.title'));
  return (
    <Page title={t('crash.title')} subtitle={t('crash.text')}>
      <ButtonRow>
        <PrimaryButton icon="refresh" onClick={() => window.location.reload()}>
          {t('crash.reload')}
        </PrimaryButton>
        <SecondaryButton to="/" icon="home">
          {t('notFound.home')}
        </SecondaryButton>
      </ButtonRow>
    </Page>
  );
}

import { useTranslation } from 'react-i18next';
import { usePageTitle } from '../../app/usePageTitle';
import { ComingSoon } from '../../ui/ComingSoon';
import { Page } from '../../ui/Page';
import { ActionSettingRow } from '../../ui/SettingRow';
import styles from '../settings/Info.module.css';

/** Shown, not supported yet. */
export function SuggestPage() {
  const { t } = useTranslation('suggest');
  usePageTitle(t('title'));
  return (
    <Page title={t('title')} subtitle={t('subtitle')}>
      <div className={styles.section}>
        <ComingSoon>
          {(trigger) => (
            <ActionSettingRow
              {...trigger}
              icon="addPlace"
              title={t('add')}
              description={t('addText')}
            />
          )}
        </ComingSoon>
        <ComingSoon>
          {(trigger) => (
            <ActionSettingRow
              {...trigger}
              icon="inbox"
              title={t('mine')}
              description={t('mineText')}
            />
          )}
        </ComingSoon>
      </div>
    </Page>
  );
}

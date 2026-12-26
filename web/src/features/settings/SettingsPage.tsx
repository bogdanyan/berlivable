import type { ReactNode } from 'react';
import { useTranslation } from 'react-i18next';
import { usePageTitle } from '../../app/usePageTitle';
import { serializeFilters, useFilters } from '../../state/filters';
import {
  isApproximate,
  requestLocation,
  turnLocationOff,
  useLocationState,
} from '../../state/location';
import { ComingSoon } from '../../ui/ComingSoon';
import { Page } from '../../ui/Page';
import { LanguageSwitch, TextSizeSwitch, ThemeSwitch } from '../../ui/PreferenceSwitches';
import { SectionHeader } from '../../ui/SectionHeader';
import { ActionSettingRow, ToggleSettingRow } from '../../ui/SettingRow';
import { Version } from '../../ui/Version';
import styles from './Info.module.css';

const Section = ({ title, children }: { title: string; children: ReactNode }) => (
  <section className={styles.section}>
    <SectionHeader>{title}</SectionHeader>
    {children}
  </section>
);

export function SettingsPage() {
  const { t } = useTranslation(['settings', 'common']);
  const [filters] = useFilters();
  const location = useLocationState();
  const { status } = location;
  usePageTitle(t('title'));
  const search = serializeFilters(filters).toString();

  return (
    <Page title={t('title')}>
      <div className={styles.stack}>
        <Section title={t('common:language.label')}>
          <LanguageSwitch />
        </Section>
        <Section title={t('common:theme.label')}>
          <ThemeSwitch />
        </Section>
        <Section title={t('common:textSize.label')}>
          <TextSizeSwitch />
        </Section>
        <Section title={t('sections.location')}>
          <ToggleSettingRow
            icon={status === 'denied' ? 'pinOff' : 'locate'}
            title={t('location.title')}
            description={t('location.text')}
            checked={status === 'on' || status === 'locating'}
            onChange={(wanted) => {
              if (wanted) void requestLocation();
              else turnLocationOff();
            }}
          />
          {/* Always mounted, so that screen readers announce the outcome. */}
          <p role="status" className={styles.note}>
            {status !== 'off' &&
              t(isApproximate(location) ? 'location.approximate' : `location.${status}`)}
          </p>
        </Section>
        <Section title={t('sections.account')}>
          <ComingSoon>
            {(trigger) => (
              <ActionSettingRow
                {...trigger}
                icon="user"
                title={t('account.title')}
                description={t('account.text')}
              />
            )}
          </ComingSoon>
        </Section>
        <Section title={t('sections.about')}>
          <ActionSettingRow
            icon="database"
            title={t('dataSources.title')}
            description={t('dataSources.link')}
            to={{ pathname: '/data-sources', search }}
          />
          <ActionSettingRow
            icon="accessible"
            title={t('accessibility.title')}
            description={t('accessibility.link')}
            to={{ pathname: '/accessibility', search }}
          />
          <ActionSettingRow
            icon="info"
            title={t('legal.title')}
            description={t('legal.link')}
            to={{ pathname: '/legal', search }}
          />
          <p className={styles.version}>
            <Version />
          </p>
        </Section>
      </div>
    </Page>
  );
}

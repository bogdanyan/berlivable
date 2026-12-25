import { useTranslation } from 'react-i18next';
import { usePageTitle } from '../../app/usePageTitle';
import { Card } from '../../ui/Card';
import { DetailScaffold } from '../../ui/Page';
import { SectionHeader } from '../../ui/SectionHeader';
import { ExternalLink, LicenceName } from './ExternalLink';
import { Fact, Facts } from './Facts';
import { DATA_LICENCE, DATASETS, MAP_SERVICES, PROVIDER, PUBLISHER } from './sources';
import styles from './Info.module.css';

const STEPS = ['download', 'compare', 'review', 'keep', 'remove'] as const;

/** States only what `THIRD_PARTY.md` and the README files say. */
export function DataSourcesPage() {
  const { t } = useTranslation('settings', { keyPrefix: 'dataSources' });
  usePageTitle(t('title'));
  return (
    <DetailScaffold title={t('title')}>
      <div className={styles.stack}>
        <p>{t('intro')}</p>

        <section className={styles.section}>
          <SectionHeader>{t('datasets')}</SectionHeader>
          {DATASETS.map(({ key, title, url }) => (
            <Card key={key}>
              <h3 className={styles.cardTitle}>
                <ExternalLink href={url} lang="de">
                  {title}
                </ExternalLink>
              </h3>
              <p>{t(key)}</p>
              <Facts>
                <Fact term={t('publisher')}>
                  <span lang="de">{PUBLISHER}</span>
                </Fact>
                <Fact term={t('provider')}>
                  <span lang="de">{PROVIDER}</span>
                </Fact>
                <Fact term={t('licence')}>
                  <LicenceName licence={DATA_LICENCE} />
                </Fact>
              </Facts>
            </Card>
          ))}
        </section>

        <section className={styles.section}>
          <SectionHeader>{t('processing')}</SectionHeader>
          <ol className={styles.steps}>
            {STEPS.map((step) => (
              <li key={step}>{t(`steps.${step}`)}</li>
            ))}
          </ol>
        </section>

        <section className={styles.section}>
          <SectionHeader>{t('maps')}</SectionHeader>
          <p>{t('mapsIntro')}</p>
          {MAP_SERVICES.map(({ key, name, url, licence, credit }) => (
            <Card key={key}>
              <h3 className={styles.cardTitle}>
                <ExternalLink href={url}>{name}</ExternalLink>
              </h3>
              <p>{t(key)}</p>
              <Facts>
                <Fact term={t('licence')}>
                  <LicenceName licence={licence} />
                </Fact>
                <Fact term={t('credit')}>{credit(new Date().getFullYear())}</Fact>
              </Facts>
            </Card>
          ))}
        </section>
      </div>
    </DetailScaffold>
  );
}

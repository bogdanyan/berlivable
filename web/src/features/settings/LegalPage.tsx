import { useTranslation } from 'react-i18next';
import { usePageTitle } from '../../app/usePageTitle';
import { DetailScaffold } from '../../ui/Page';
import { SectionHeader } from '../../ui/SectionHeader';
import { ExternalLink } from './ExternalLink';
import styles from './Info.module.css';

const PRIVACY = ['controller', 'hosting', 'location', 'storage', 'services', 'rights'] as const;
const PROVIDER = 'https://github.com/bogdanyan';

export function LegalPage() {
  const { t } = useTranslation('settings', { keyPrefix: 'legal' });
  usePageTitle(t('title'));
  return (
    <DetailScaffold title={t('title')}>
      <div className={styles.stack}>
        <section className={styles.section}>
          <SectionHeader>{t('imprint.title')}</SectionHeader>
          <div>
            <h3 className={styles.cardTitle}>{t('imprint.provider.title')}</h3>
            <p>
              <ExternalLink href={PROVIDER}>{t('imprint.provider.link')}</ExternalLink>
            </p>
          </div>
        </section>
        <section className={styles.section}>
          <SectionHeader>{t('privacy.title')}</SectionHeader>
          {PRIVACY.map((part) => (
            <div key={part} className={styles.section}>
              <h3 className={styles.cardTitle}>{t(`privacy.${part}.title`)}</h3>
              <p>{t(`privacy.${part}.text`)}</p>
            </div>
          ))}
        </section>
      </div>
    </DetailScaffold>
  );
}

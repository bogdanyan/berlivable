import { useTranslation } from 'react-i18next';
import { usePageTitle } from '../../app/usePageTitle';
import { DetailScaffold } from '../../ui/Page';
import { SectionHeader } from '../../ui/SectionHeader';
import { Notice } from '../../ui/StateViews';
import styles from './Info.module.css';

const SECTIONS = {
  imprint: ['provider', 'contact'],
  privacy: ['controller', 'hosting', 'location', 'storage', 'services', 'rights'],
} as const;

/**
 * The project owner supplies the texts in `src/i18n/{de,en}/settings.json` under `legal`. Then the
 * notice and the `placeholder` style go.
 */
export function LegalPage() {
  const { t } = useTranslation('settings', { keyPrefix: 'legal' });
  usePageTitle(t('title'));
  return (
    <DetailScaffold title={t('title')}>
      <div className={styles.stack}>
        <Notice>{t('missing')}</Notice>
        {Object.entries(SECTIONS).map(([section, parts]) => (
          <section key={section} className={styles.section}>
            <SectionHeader>{t(`${section}.title`)}</SectionHeader>
            {parts.map((part) => (
              <div key={part} className={styles.section}>
                <h3 className={styles.cardTitle}>{t(`${section}.${part}.title`)}</h3>
                <p className={styles.placeholder}>{t(`${section}.${part}.text`)}</p>
              </div>
            ))}
          </section>
        ))}
      </div>
    </DetailScaffold>
  );
}

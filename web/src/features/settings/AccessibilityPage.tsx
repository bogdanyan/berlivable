import { useTranslation } from 'react-i18next';
import { usePageTitle } from '../../app/usePageTitle';
import { DetailScaffold } from '../../ui/Page';
import { SectionHeader } from '../../ui/SectionHeader';
import { ExternalLink } from './ExternalLink';
import styles from './Info.module.css';

const SECTIONS = {
  features: ['list', 'wheelchair', 'keyboard', 'text', 'contrast'],
  tested: ['axe', 'keyboard', 'people'],
  limits: ['map', 'data', 'german', 'baseMap'],
} as const;
const ISSUES = 'https://github.com/bogdanyan/berlivable/issues';

/** States only what is built and tested. Change it together with `web/README.md`. */
export function AccessibilityPage() {
  const { t } = useTranslation('settings', { keyPrefix: 'accessibility' });
  usePageTitle(t('title'));
  return (
    <DetailScaffold title={t('title')}>
      <div className={styles.stack}>
        <p>{t('intro')}</p>
        {Object.entries(SECTIONS).map(([section, points]) => (
          <section key={section} className={styles.section}>
            <SectionHeader>{t(`${section}.title`)}</SectionHeader>
            <ul className={styles.points}>
              {points.map((point) => (
                <li key={point}>{t(`${section}.${point}`)}</li>
              ))}
            </ul>
          </section>
        ))}
        <section className={styles.section}>
          <SectionHeader>{t('contact.title')}</SectionHeader>
          <p>{t('contact.text')}</p>
          <p>
            <ExternalLink href={ISSUES}>{t('contact.link')}</ExternalLink>
          </p>
        </section>
      </div>
    </DetailScaffold>
  );
}

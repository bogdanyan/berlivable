import type { ReactNode } from 'react';
import { useTranslation } from 'react-i18next';
import { PrimaryButton, TextButton } from './Button';
import type { IconName } from './Icon';
import { IconTile } from './Tag';
import styles from './Onboarding.module.css';

interface OnboardingPageProps {
  /** Decorative; it fills the space above the text. */
  art: ReactNode;
  title: string;
  titleAs?: 'h1' | 'h3';
  subtitle: ReactNode;
  features?: readonly { icon: IconName; title: string; text: string }[];
  primary: { label: string; onClick: () => void; loading?: boolean };
  /** A quiet way past this step. */
  secondary?: { label: string; onClick: () => void };
}

/** One step of the introduction. The caller owns the steps and what happens next. */
export const OnboardingPage = ({
  art,
  title,
  titleAs: Heading = 'h1',
  subtitle,
  features = [],
  primary,
  secondary,
}: OnboardingPageProps) => (
  <div className={styles.page}>
    <div className={styles.art}>{art}</div>
    <Heading className={styles.title}>{title}</Heading>
    <p className={styles.subtitle}>{subtitle}</p>
    {features.length > 0 && (
      <ul role="list" className={styles.features}>
        {features.map((feature) => (
          <li key={feature.title} className={styles.feature}>
            <IconTile icon={feature.icon} size="lg" />
            <div>
              <p className={styles.featureTitle}>{feature.title}</p>
              <p className={styles.featureText}>{feature.text}</p>
            </div>
          </li>
        ))}
      </ul>
    )}
    <div className={styles.actions}>
      <PrimaryButton onClick={primary.onClick} loading={primary.loading}>
        {primary.label}
      </PrimaryButton>
      {secondary && (
        <TextButton onClick={secondary.onClick} disabled={primary.loading}>
          {secondary.label}
        </TextButton>
      )}
    </div>
  </div>
);

/** Shows the current step. `current` counts from 1. */
export function OnboardingDots({ current, total }: { current: number; total: number }) {
  const { t } = useTranslation('common');
  return (
    <div role="img" aria-label={t('pageOf', { current, total })} className={styles.dots}>
      {Array.from({ length: total }, (_, index) => (
        <span key={index} className={index + 1 === current ? styles.current : undefined} />
      ))}
    </div>
  );
}

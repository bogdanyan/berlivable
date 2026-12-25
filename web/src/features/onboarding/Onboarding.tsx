import { useEffect, useRef, useState } from 'react';
import { useTranslation } from 'react-i18next';
import { usePageTitle } from '../../app/usePageTitle';
import { requestLocation } from '../../state/location';
import { BrandWordmark } from '../../ui/Brand';
import { Icon } from '../../ui/Icon';
import { OnboardingDots, OnboardingPage } from '../../ui/Onboarding';
import styles from './Onboarding.module.css';

const STEPS = 2;

export function Onboarding({ onDone }: { onDone: () => void }) {
  const { t } = useTranslation('onboarding');
  const [step, setStep] = useState(1);
  const main = useRef<HTMLElement>(null);
  usePageTitle(t('title'));

  // The next step replaces the text, so the focus moves to its title.
  useEffect(() => {
    if (step === 1) return;
    const title = main.current?.querySelector('h1');
    if (!title) return;
    title.tabIndex = -1;
    title.focus({ preventScroll: true });
    window.scrollTo({ top: 0 });
  }, [step]);

  const feature = (name: string) => ({ title: t(`${name}.title`), text: t(`${name}.text`) });

  return (
    <main ref={main} className={styles.screen}>
      {step === 1 ? (
        <OnboardingPage
          key="intro"
          art={<BrandWordmark size="lg" />}
          title={t('intro.title')}
          subtitle={t('intro.text')}
          features={[
            { icon: 'clock', ...feature('intro.open') },
            { icon: 'filters', ...feature('intro.filters') },
            { icon: 'database', ...feature('intro.source') },
          ]}
          primary={{ label: t('next'), onClick: () => setStep(2) }}
          secondary={{ label: t('skip'), onClick: onDone }}
        />
      ) : (
        <OnboardingPage
          key="location"
          art={
            <span className={styles.art}>
              <Icon name="locate" size={96} />
            </span>
          }
          title={t('location.title')}
          subtitle={t('location.text')}
          features={[
            { icon: 'navigation', ...feature('location.distance') },
            { icon: 'settings', ...feature('location.optional') },
          ]}
          primary={{
            label: t('location.allow'),
            onClick: () => {
              // Not awaited: a permission prompt that nobody answers must not block the way in.
              void requestLocation();
              onDone();
            },
          }}
          secondary={{ label: t('location.later'), onClick: onDone }}
        />
      )}
      <OnboardingDots current={step} total={STEPS} />
    </main>
  );
}

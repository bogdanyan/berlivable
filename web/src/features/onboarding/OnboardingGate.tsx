import { useState, type ReactNode } from 'react';
import { useLocation } from 'react-router';
import { Onboarding } from './Onboarding';

const STORAGE_KEY = 'onboarded';

function wasOnboarded(): boolean {
  try {
    return localStorage.getItem(STORAGE_KEY) === 'yes';
  } catch {
    return false;
  }
}

function remember() {
  try {
    localStorage.setItem(STORAGE_KEY, 'yes');
  } catch {
    // The introduction then returns with the next visit, and can be skipped again.
  }
}

/**
 * Shows the introduction instead of the app on a first visit to `/`. Only the address the app was
 * opened with counts, so a link to a screen or to a filtered list is never interrupted.
 */
export function OnboardingGate({ children }: { children: ReactNode }) {
  const { pathname, search } = useLocation();
  const [visible, setVisible] = useState(() => pathname === '/' && !search && !wasOnboarded());
  if (!visible) return children;
  return (
    <Onboarding
      onDone={() => {
        remember();
        setVisible(false);
      }}
    />
  );
}

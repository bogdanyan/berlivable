import { useEffect, useRef, useState, type MouseEvent, type ReactNode } from 'react';
import { useTranslation } from 'react-i18next';
import { IconButton } from './Button';
import styles from './Toast.module.css';

export interface ComingSoonTriggerProps {
  type: 'button';
  /** A control without an event to pass on, such as a switch that stays off, calls it with none. */
  onClick: (event?: MouseEvent) => void;
}

interface Props {
  /** Renders the control. Spread the given props onto a `<button>`. */
  children: (trigger: ComingSoonTriggerProps) => ReactNode;
}

/** The only way a control for an unsupported feature responds. It never sends a request. */
export function ComingSoon({ children }: Props) {
  const { t } = useTranslation('common');
  const [open, setOpen] = useState(false);
  const root = useRef<HTMLSpanElement>(null);

  useEffect(() => {
    if (!open) return;
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key === 'Escape') setOpen(false);
    };
    const onLeave = (event: Event) => {
      if (!root.current?.contains(event.target as Node)) setOpen(false);
    };
    document.addEventListener('keydown', onKeyDown);
    document.addEventListener('pointerdown', onLeave);
    document.addEventListener('focusin', onLeave);
    return () => {
      document.removeEventListener('keydown', onKeyDown);
      document.removeEventListener('pointerdown', onLeave);
      document.removeEventListener('focusin', onLeave);
    };
  }, [open]);

  return (
    <span ref={root} className={styles.inlineRoot}>
      {children({
        type: 'button',
        onClick: (event) => {
          event?.preventDefault();
          setOpen(true);
        },
      })}
      <span className={open ? styles.bar : styles.idle}>
        {/* Always mounted: screen readers announce changes only in a region they already know. */}
        <span role="status">{open && t('comingSoon.message')}</span>
        {open && (
          <IconButton icon="close" label={t('comingSoon.dismiss')} onClick={() => setOpen(false)} />
        )}
      </span>
    </span>
  );
}

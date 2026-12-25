import {
  createContext,
  useCallback,
  useContext,
  useEffect,
  useRef,
  useState,
  type ReactNode,
} from 'react';
import { useTranslation } from 'react-i18next';
import { IconButton } from './Button';
import styles from './Toast.module.css';

const DURATION_MS = 8000;

interface ToastContent {
  message: string;
  /** A shortcut only: the message disappears, so offer the same action elsewhere too. */
  action?: { label: string; onClick: () => void };
}

const ToastContext = createContext<((content: ToastContent) => void) | null>(null);

/** Returns `showToast({ message, action? })`. A new message replaces the current one. */
export function useToast() {
  const show = useContext(ToastContext);
  if (!show) throw new Error('useToast needs a ToastProvider');
  return show;
}

export function ToastProvider({ children }: { children: ReactNode }) {
  const { t } = useTranslation('common');
  const [toast, setToast] = useState<ToastContent | null>(null);
  const [hovered, setHovered] = useState(false);
  const [focused, setFocused] = useState(false);
  const bar = useRef<HTMLDivElement>(null);
  const paused = hovered || focused;

  const close = useCallback(() => {
    setToast(null);
    setHovered(false);
    setFocused(false);
  }, []);

  useEffect(() => {
    if (!toast || paused) return;
    const timer = setTimeout(close, DURATION_MS);
    return () => clearTimeout(timer);
  }, [toast, paused, close]);

  useEffect(() => {
    if (!toast) return;
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key === 'Escape') close();
    };
    const onPointerDown = (event: Event) => {
      if (!bar.current?.contains(event.target as Node)) close();
    };
    const pauses = new AbortController();
    const pause = (type: string, set: (value: boolean) => void, value: boolean) =>
      bar.current?.addEventListener(type, () => set(value), { signal: pauses.signal });
    pause('pointerenter', setHovered, true);
    pause('pointerleave', setHovered, false);
    pause('focusin', setFocused, true);
    pause('focusout', setFocused, false);
    document.addEventListener('keydown', onKeyDown);
    document.addEventListener('pointerdown', onPointerDown);
    return () => {
      pauses.abort();
      document.removeEventListener('keydown', onKeyDown);
      document.removeEventListener('pointerdown', onPointerDown);
    };
  }, [toast, close]);

  return (
    <ToastContext value={setToast}>
      {children}
      <div ref={bar} className={toast ? styles.bar : styles.idle}>
        {/* Always mounted: screen readers announce changes only in a region they already know. */}
        <div role="status">{toast?.message}</div>
        {toast?.action && (
          <button
            type="button"
            className={styles.action}
            onClick={() => {
              toast.action?.onClick();
              close();
            }}
          >
            {toast.action.label}
          </button>
        )}
        {toast && <IconButton icon="close" label={t('dismiss')} onClick={close} />}
      </div>
    </ToastContext>
  );
}

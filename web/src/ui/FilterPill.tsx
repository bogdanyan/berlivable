import type { ReactNode } from 'react';
import styles from './FilterPill.module.css';

interface Props {
  children: ReactNode;
  selected: boolean;
  onToggle: () => void;
}

/** A filter that is on or off, such as "Open now" above the map. */
export const FilterPill = ({ children, selected, onToggle }: Props) => (
  <button type="button" className={styles.target} aria-pressed={selected} onClick={onToggle}>
    <span className={styles.pill}>{children}</span>
  </button>
);

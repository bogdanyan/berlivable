import type { ReactNode } from 'react';
import { Icon, type IconName } from './Icon';
import styles from './InfoChip.module.css';

interface Props {
  children: ReactNode;
  icon?: IconName;
  /** `positive`: open, accessible. `negative`: closed, no pets. `info`: dates, source. */
  tone?: 'neutral' | 'positive' | 'negative' | 'info';
}

/** A short fact about a place. The text must carry the meaning without the colour. */
export const InfoChip = ({ children, icon, tone = 'neutral' }: Props) => (
  <li className={`${styles.chip} ${styles[tone]}`}>
    {icon && <Icon name={icon} size={14} />}
    {children}
  </li>
);

/** The list around `InfoChip`s. Put the most useful fact first. */
export const InfoChips = ({ children }: { children: ReactNode }) => (
  <ul role="list" className={styles.chips}>
    {children}
  </ul>
);

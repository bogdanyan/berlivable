import type { ReactNode } from 'react';
import styles from './SectionHeader.module.css';

interface Props {
  children: ReactNode;
  as?: 'h2' | 'h3';
  id?: string;
  /** Shown at the end of the line, such as a count or a link. */
  trailing?: ReactNode;
}

export const SectionHeader = ({ children, as: Heading = 'h2', id, trailing }: Props) => (
  <div className={styles.header}>
    <Heading id={id} className={styles.title}>
      {children}
    </Heading>
    {trailing}
  </div>
);

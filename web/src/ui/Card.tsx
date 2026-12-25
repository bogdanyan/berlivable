import type { ComponentProps, ReactNode } from 'react';
import { Link, type LinkProps } from 'react-router';
import styles from './Card.module.css';

interface Common {
  children: ReactNode;
  /** Adds a shadow, for a card that floats over other content. */
  elevated?: boolean;
  /** `row` for list rows, `none` for content that brings its own padding. */
  padding?: 'card' | 'row' | 'none';
}

type CardProps = Common &
  (
    | ({ to?: undefined; onClick?: undefined } & Omit<ComponentProps<'div'>, 'className'>)
    | ({ to?: undefined } & Omit<ComponentProps<'button'>, 'className'>)
    | Omit<LinkProps, 'className'>
  );

/** A surface. With `to` or `onClick` the whole card is one link or button. */
export function Card({ children, elevated, padding = 'card', ...rest }: CardProps) {
  const className = [styles.card, styles[padding], elevated && styles.elevated]
    .filter(Boolean)
    .join(' ');
  if (rest.to !== undefined) {
    return (
      <Link {...rest} className={`${className} ${styles.interactive}`}>
        {children}
      </Link>
    );
  }
  if (rest.onClick !== undefined) {
    return (
      <button
        type="button"
        {...(rest as ComponentProps<'button'>)}
        className={`${className} ${styles.interactive}`}
      >
        {children}
      </button>
    );
  }
  return (
    <div {...(rest as ComponentProps<'div'>)} className={className}>
      {children}
    </div>
  );
}

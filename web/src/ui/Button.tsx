import type { ComponentProps, MouseEvent, ReactNode } from 'react';
import { Link, type LinkProps } from 'react-router';
import { Icon, type IconName } from './Icon';
import { Spinner } from './Spinner';
import styles from './Button.module.css';

interface Common {
  children: ReactNode;
  icon?: IconName;
  /** Less side padding, for buttons that share a row. */
  compact?: boolean;
  /** As wide as its content instead of the full width. */
  inline?: boolean;
}

type ActionProps = Common & {
  to?: undefined;
  href?: undefined;
  /** Shows a spinner and ignores clicks. */
  loading?: boolean;
} & Omit<ComponentProps<'button'>, 'className'>;
type RouteProps = Common & { href?: undefined } & Omit<LinkProps, 'className'>;
type ExternalProps = Common & { to?: undefined; href: string } & Omit<
    ComponentProps<'a'>,
    'className'
  >;

/** `onClick` makes a button, `to` a link inside the app, `href` a link to another site. */
export type ButtonProps = ActionProps | RouteProps | ExternalProps;

function BaseButton({ kind, ...props }: ButtonProps & { kind: string | undefined }) {
  const { children, icon, compact, inline, ...rest } = props;
  const className = [styles.button, kind, compact && styles.compact, inline && styles.inline]
    .filter(Boolean)
    .join(' ');
  const content = (
    <>
      {icon && <Icon name={icon} />}
      <span>{children}</span>
    </>
  );
  if (rest.to !== undefined) {
    return (
      <Link {...rest} className={className}>
        {content}
      </Link>
    );
  }
  if (rest.href !== undefined) {
    return (
      <a {...rest} className={className}>
        {content}
      </a>
    );
  }
  const { loading = false, onClick, type = 'button', ...button } = rest;
  return (
    <button
      {...button}
      type={type}
      className={className}
      // Not `disabled`: that would drop the keyboard focus.
      aria-disabled={loading || undefined}
      aria-busy={loading || undefined}
      onClick={(event: MouseEvent<HTMLButtonElement>) => {
        if (loading) event.preventDefault();
        else onClick?.(event);
      }}
    >
      {loading ? (
        <>
          <span className={styles.spinner}>
            <Spinner />
          </span>
          <span className={styles.hiddenLabel}>{children}</span>
        </>
      ) : (
        content
      )}
    </button>
  );
}

/** The main action of a screen. */
export const PrimaryButton = (props: ButtonProps) => (
  <BaseButton {...props} kind={styles.primary} />
);

/** Every other action. */
export const SecondaryButton = (props: ButtonProps) => (
  <BaseButton {...props} kind={styles.secondary} />
);

/** An action that should stay in the background, such as "Skip". */
export const TextButton = (props: ButtonProps) => <BaseButton {...props} kind={styles.text} />;

interface ButtonRowProps {
  children: ReactNode;
  /** One below the other on a phone. */
  stacked?: boolean;
}

/** Buttons of equal width side by side. They stack when they do not fit. */
export const ButtonRow = ({ children, stacked }: ButtonRowProps) => (
  <div className={`${styles.row} ${stacked ? styles.stacked : ''}`}>{children}</div>
);

interface IconButtonProps extends Omit<ComponentProps<'button'>, 'className' | 'children'> {
  icon: IconName;
  /** Accessible name and tooltip. */
  label: string;
}

export const IconButton = ({ icon, label, type = 'button', ...rest }: IconButtonProps) => (
  <button {...rest} type={type} className={styles.iconButton} aria-label={label} title={label}>
    <Icon name={icon} size={22} />
  </button>
);

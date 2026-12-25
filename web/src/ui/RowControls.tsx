import type { ReactNode } from 'react';
import { Link, type To } from 'react-router';
import { Icon, type IconName } from './Icon';
import styles from './RowControls.module.css';

/** One line of `RowSelect` and `RowButton`. The first one gets more room. */
export const RowControls = ({ children }: { children: ReactNode }) => (
  <div className={styles.controls}>{children}</div>
);

interface ButtonCommon {
  icon: IconName;
  children: ReactNode;
  /** Something behind this control is active, such as a filter. The text must say so too. */
  accent?: boolean;
}

/** A bordered control with an icon: a link with `to`, otherwise a button. */
export function RowButton({
  icon,
  children,
  accent,
  ...action
}: ButtonCommon & ({ to: To } | { to?: undefined; onClick: () => void })) {
  const className = `${styles.control} ${accent ? styles.accent : ''}`;
  const content = (
    <>
      <span className={styles.icon}>
        <Icon name={icon} />
      </span>
      <span className={styles.text}>{children}</span>
    </>
  );
  return action.to === undefined ? (
    <button type="button" className={className} onClick={action.onClick}>
      {content}
    </button>
  ) : (
    <Link to={action.to} className={className}>
      {content}
    </Link>
  );
}

interface SelectProps<Value extends string> {
  icon: IconName;
  /** Accessible name. The visible text is the chosen option, so make options self-explanatory. */
  label: string;
  options: readonly { value: Value; label: string; disabled?: boolean }[];
  value: Value;
  onChange: (value: Value) => void;
}

/** A native select in the same shape, for sorting. */
export const RowSelect = <Value extends string>({
  icon,
  label,
  options,
  value,
  onChange,
}: SelectProps<Value>) => (
  <span className={`${styles.control} ${styles.selectFrame}`}>
    <span className={styles.icon}>
      <Icon name={icon} />
    </span>
    <select
      className={styles.select}
      aria-label={label}
      value={value}
      onChange={(event) => onChange(event.target.value as Value)}
    >
      {options.map((option) => (
        <option key={option.value} value={option.value} disabled={option.disabled}>
          {option.label}
        </option>
      ))}
    </select>
    <span className={styles.chevron}>
      <Icon name="chevronDown" />
    </span>
  </span>
);

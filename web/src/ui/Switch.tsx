import type { ComponentProps } from 'react';
import styles from './Switch.module.css';

interface Props extends Omit<ComponentProps<'input'>, 'type' | 'role' | 'className' | 'onChange'> {
  checked: boolean;
  onChange: (checked: boolean) => void;
}

/** The bare switch. Give it a label at least 44 px high, or use `ToggleSettingRow`. */
export const Switch = ({ onChange, ...rest }: Props) => (
  <input
    {...rest}
    type="checkbox"
    role="switch"
    className={styles.switch}
    onChange={(event) => onChange(event.target.checked)}
  />
);

import { useId, type MouseEvent, type ReactNode } from 'react';
import type { To } from 'react-router';
import { Card } from './Card';
import { Icon, type IconName } from './Icon';
import { Switch } from './Switch';
import { IconTile } from './Tag';
import styles from './SettingRow.module.css';

interface Texts {
  icon: IconName;
  title: ReactNode;
  description?: ReactNode;
}

function RowContent({
  icon,
  title,
  description,
  muted,
  ids,
}: Texts & { muted?: boolean; ids?: { title: string; description: string } }) {
  return (
    <>
      <IconTile icon={icon} muted={muted} />
      <span className={styles.texts}>
        <span id={ids?.title} className={`${styles.title} ${muted ? styles.muted : ''}`}>
          {title}
        </span>
        {description && (
          <span id={ids?.description} className={styles.description}>
            {description}
          </span>
        )}
      </span>
    </>
  );
}

interface ToggleProps extends Texts {
  checked: boolean;
  onChange: (checked: boolean) => void;
  disabled?: boolean;
}

/** A setting that is on or off. A click anywhere on the row changes it. */
export function ToggleSettingRow({ checked, onChange, disabled, ...texts }: ToggleProps) {
  const id = useId();
  const ids = { title: `${id}-title`, description: `${id}-description` };
  return (
    <Card padding="none">
      <label htmlFor={id} className={`${styles.row} ${disabled ? '' : styles.toggle}`}>
        <RowContent {...texts} muted={disabled} ids={ids} />
        <Switch
          id={id}
          checked={checked}
          onChange={onChange}
          disabled={disabled}
          aria-labelledby={ids.title}
          aria-describedby={texts.description ? ids.description : undefined}
        />
      </label>
    </Card>
  );
}

type ActionProps = Texts & {
  /** `null` for a row that does not lead anywhere, such as an action in place. */
  trailing?: IconName | null;
} & (
    | { to: To }
    | {
        to?: undefined;
        type?: 'button';
        onClick: (event: MouseEvent<HTMLButtonElement>) => void;
        disabled?: boolean;
      }
  );

/** A row that opens a page (`to`) or does something (`onClick`). */
export function ActionSettingRow({
  icon,
  title,
  description,
  trailing = 'chevronRight',
  ...action
}: ActionProps) {
  const muted = action.to === undefined && action.disabled;
  return (
    <Card padding="none" {...action}>
      <span className={styles.row}>
        <RowContent icon={icon} title={title} description={description} muted={muted} />
        {trailing && (
          <span className={styles.trailing}>
            <Icon name={trailing} />
          </span>
        )}
      </span>
    </Card>
  );
}

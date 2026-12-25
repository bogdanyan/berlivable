import type { CSSProperties, ReactNode } from 'react';
import { useTranslation } from 'react-i18next';
import { tagLabel, tagStyle } from '../state/tags';
import { Icon, type IconName } from './Icon';
import styles from './Tag.module.css';

const colorOf = (tag: string) => ({ '--tag': `var(${tagStyle(tag).color})` }) as CSSProperties;

interface TagIconProps {
  /** Machine name, such as `drinking_water`. */
  tag: string;
  size?: number;
  /** Set it when the tag's name stands next to the icon. */
  decorative?: boolean;
}

export function TagIcon({ tag, size = 24, decorative = false }: TagIconProps) {
  const { t } = useTranslation('common');
  const mask = `url("${tagStyle(tag).icon}")`;
  return (
    <span
      className={styles.icon}
      style={{ ...colorOf(tag), width: size, height: size, maskImage: mask, WebkitMaskImage: mask }}
      {...(decorative ? { 'aria-hidden': true } : { role: 'img', 'aria-label': tagLabel(tag, t) })}
    />
  );
}

/** A tag icon in a tinted frame. It only shows a tag; the control is `TagToggle`. */
export const TagIconTile = ({
  size = 'md',
  ...icon
}: Omit<TagIconProps, 'size'> & { size?: 'sm' | 'md' }) => (
  <span className={`${styles.tile} ${styles.tinted} ${styles[size]}`} style={colorOf(icon.tag)}>
    <TagIcon {...icon} size={size === 'sm' ? 16 : 22} />
  </span>
);

/** The same frame for an interface icon. */
export const IconTile = ({
  icon,
  size = 'md',
  muted = false,
}: {
  icon: IconName;
  size?: 'md' | 'lg';
  muted?: boolean;
}) => (
  <span className={`${styles.tile} ${styles[size]} ${muted ? styles.muted : styles.chrome}`}>
    <Icon name={icon} size={size === 'lg' ? 26 : 22} />
  </span>
);

/** Shows a selected tag also without its colour. Takes no room in the layout. */
const SelectedMark = () => (
  <span className={styles.mark}>
    <Icon name="check" size={10} />
  </span>
);

interface ToggleProps {
  tag: string;
  selected: boolean;
  onToggle: () => void;
}

/** A tag filter as an icon only, for the row above the map. */
export function TagToggle({ tag, selected, onToggle }: ToggleProps) {
  const { t } = useTranslation('common');
  const label = tagLabel(tag, t);
  return (
    <button
      type="button"
      className={`${styles.tile} ${styles.toggle}`}
      style={colorOf(tag)}
      aria-pressed={selected}
      aria-label={label}
      title={label}
      onClick={onToggle}
    >
      <TagIcon tag={tag} size={22} decorative />
      {selected && <SelectedMark />}
    </button>
  );
}

/** A tag filter with its action label, for the grid on Home. `note`: "No open data yet". */
export function CategoryTile({ tag, selected, onToggle, note }: ToggleProps & { note?: string }) {
  const { t } = useTranslation('common');
  const { actionKey } = tagStyle(tag);
  return (
    <button
      type="button"
      className={`${styles.category} ${styles.toggle}`}
      style={colorOf(tag)}
      aria-pressed={selected}
      onClick={onToggle}
    >
      <TagIcon tag={tag} size={26} decorative />
      <span className={styles.categoryLabel}>{actionKey ? t(actionKey) : tagLabel(tag, t)}</span>
      {note && <span className={styles.categoryNote}>{note}</span>}
      {selected && <SelectedMark />}
    </button>
  );
}

/** Lays out `CategoryTile`s: four in a row, seven in a wide column, fewer for large text. */
export const CategoryGrid = ({ children }: { children: ReactNode }) => (
  <div className={styles.gridContainer}>
    <div className={styles.grid}>{children}</div>
  </div>
);

/** One tag of a place with its note. */
export function TagDetailRow({
  tag,
  note,
  noteLang,
}: {
  tag: string;
  note?: string | null;
  /** For a note that is dataset text and stays in German. */
  noteLang?: string;
}) {
  const { t } = useTranslation('common');
  return (
    <div className={styles.detail}>
      <TagIconTile tag={tag} size="sm" decorative />
      <div>
        <p className={styles.detailTitle}>{tagLabel(tag, t)}</p>
        {note && (
          <p className={styles.detailNote} lang={noteLang}>
            {note}
          </p>
        )}
      </div>
    </div>
  );
}

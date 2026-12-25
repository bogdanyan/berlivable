import babyChanging from '../ui/icons/baby_changing.svg';
import cooling from '../ui/icons/cooling.svg';
import deviceCharging from '../ui/icons/device_charging.svg';
import dogBowl from '../ui/icons/dog_bowl.svg';
import drinkingWater from '../ui/icons/drinking_water.svg';
import fallback from '../ui/icons/tag_fallback.svg';
import toilet from '../ui/icons/toilet.svg';
import wifi from '../ui/icons/wifi.svg';

export interface TagStyle {
  name: string;
  /** URL of a one-colour SVG, to be used as a CSS mask. */
  icon: string;
  /** CSS custom property that holds the category colour. */
  color: `--tag-${string}`;
  /** Keys in the `common` namespace. `null` for a tag this app does not know. */
  labelKey: string | null;
  actionKey: string | null;
}

const tag = (name: string, icon: string, color: TagStyle['color']): TagStyle => ({
  name,
  icon,
  color,
  labelKey: `tags.${name}.label`,
  actionKey: `tags.${name}.action`,
});

/** Display order. */
export const TAGS: readonly TagStyle[] = [
  tag('device_charging', deviceCharging, '--tag-charging'),
  tag('toilet', toilet, '--tag-toilet'),
  tag('drinking_water', drinkingWater, '--tag-water'),
  tag('wifi', wifi, '--tag-wifi'),
  tag('baby_changing', babyChanging, '--tag-baby'),
  tag('cooling', cooling, '--tag-cooling'),
  tag('dog_bowl', dogBowl, '--tag-dog'),
];

const byName = new Map(TAGS.map((entry) => [entry.name, entry]));

/** Never fails: the API can add tags at any time, so an unknown name gets a neutral style. */
export const tagStyle = (name: string): TagStyle =>
  byName.get(name) ?? {
    name,
    icon: fallback,
    color: '--tag-other',
    labelKey: null,
    actionKey: null,
  };

/** `t` must be able to read the `common` namespace. */
export function tagLabel(name: string, t: (key: string) => string): string {
  const { labelKey } = tagStyle(name);
  if (labelKey) return t(`common:${labelKey}`);
  const words = name.replaceAll('_', ' ').trim();
  return words.charAt(0).toUpperCase() + words.slice(1);
}

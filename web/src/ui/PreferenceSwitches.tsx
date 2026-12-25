import { useTranslation } from 'react-i18next';
import { LANGUAGES, setLanguage, type Language } from '../i18n';
import { setTheme, THEMES, useThemeChoice } from '../theme/theme';
import { setTextSize, TEXT_SIZES, useTextSize } from '../theme/textSize';
import { SegmentedControl } from './SegmentedControl';

const THEME_ICONS = { system: 'system', light: 'sun', dark: 'moon' } as const;
/** Each language is written in itself, so everyone finds their own. */
const LANGUAGE_NAMES: Record<Language, string> = { de: 'Deutsch', en: 'English' };

/** Applies and stores the choice. */
export function ThemeSwitch() {
  const { t } = useTranslation('common');
  return (
    <SegmentedControl
      label={t('theme.label')}
      options={THEMES.map((value) => ({
        value,
        label: t(`theme.${value}`),
        icon: THEME_ICONS[value],
      }))}
      value={useThemeChoice()}
      onChange={setTheme}
    />
  );
}

/** Applies and stores the choice. */
export function TextSizeSwitch() {
  const { t } = useTranslation('common');
  return (
    <SegmentedControl
      label={t('textSize.label')}
      options={TEXT_SIZES.map((value) => ({ value, label: t(`textSize.${value}`) }))}
      value={useTextSize()}
      onChange={setTextSize}
    />
  );
}

/** Applies and stores the choice. */
export function LanguageSwitch() {
  const { t, i18n } = useTranslation('common');
  return (
    <SegmentedControl
      label={t('language.label')}
      options={LANGUAGES.map((value) => ({ value, label: LANGUAGE_NAMES[value], lang: value }))}
      value={i18n.language as Language}
      onChange={(language) => void setLanguage(language)}
    />
  );
}

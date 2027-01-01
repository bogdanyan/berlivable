import { useState } from 'react';
import { useTranslation } from 'react-i18next';
import { useNavigate } from 'react-router';
import { usePageTitle } from '../../app/usePageTitle';
import {
  DEFAULT_FILTERS,
  FLAGS,
  isSupported,
  parseFilters,
  serializeFilters,
  useFilters,
  type Flag,
} from '../../state/filters';
import { PrimaryButton, SecondaryButton } from '../../ui/Button';
import { ComingSoon } from '../../ui/ComingSoon';
import type { IconName } from '../../ui/Icon';
import { cameFromInside, DetailScaffold } from '../../ui/Page';
import { ToggleSettingRow } from '../../ui/SettingRow';
import { flagKey } from './flagTexts';
import styles from './FiltersPage.module.css';

const ICONS: Record<Flag, IconName> = {
  openNow: 'clock',
  accessible: 'accessible',
  petFriendly: 'paw',
  ownerSubmitted: 'user',
  trusted: 'shieldCheck',
};

const DOUBLE_CLICK_MS = 400;

/** The second click would go back twice, or hit whatever the previous page shows at that spot. */
function ignoreDoubleClick() {
  const ignore = (event: MouseEvent) => {
    if (event.detail < 2) return;
    event.preventDefault();
    event.stopPropagation();
  };
  window.addEventListener('click', ignore, { capture: true });
  setTimeout(() => window.removeEventListener('click', ignore, { capture: true }), DOUBLE_CLICK_MS);
}

/** Edits a draft. Only *Apply* writes it, to the page the filters were opened from. */
export function FiltersPage() {
  const { t } = useTranslation('filters');
  usePageTitle(t('title'));
  const navigate = useNavigate();
  const [filters] = useFilters();
  const [draft, setDraft] = useState(filters.flags);

  const apply = () => {
    ignoreDoubleClick();
    const show = (pathname: string, search: string) => {
      const params = new URLSearchParams(search);
      const next = serializeFilters({ ...parseFilters(params), flags: draft }, params);
      void navigate({ pathname, search: next.toString() }, { replace: true });
    };
    if (!cameFromInside()) {
      show('/', window.location.search);
      return;
    }
    // Go back first, so that the history does not keep a second entry with the old filters.
    window.addEventListener(
      'popstate',
      () => show(window.location.pathname, window.location.search),
      { once: true },
    );
    void navigate(-1);
  };

  return (
    <DetailScaffold
      title={t('title')}
      actions={
        <>
          <PrimaryButton onClick={apply}>{t('apply')}</PrimaryButton>
          <SecondaryButton onClick={() => setDraft(DEFAULT_FILTERS.flags)}>
            {t('reset')}
          </SecondaryButton>
        </>
      }
    >
      <div className={styles.flags}>
        {FLAGS.map((flag) => {
          const texts = {
            icon: ICONS[flag],
            title: t(`${flagKey(flag, filters.at)}.label`),
            description: t(`${flagKey(flag, filters.at)}.description`),
          };
          return isSupported(flag) ? (
            <ToggleSettingRow
              key={flag}
              {...texts}
              checked={draft.includes(flag)}
              onChange={(on) =>
                setDraft((flags) =>
                  on ? [...flags, flag] : flags.filter((other) => other !== flag),
                )
              }
            />
          ) : (
            <ComingSoon key={flag}>
              {({ onClick }) => (
                <ToggleSettingRow {...texts} checked={false} onChange={() => onClick()} />
              )}
            </ComingSoon>
          );
        })}
      </div>
    </DetailScaffold>
  );
}

import { useTranslation } from 'react-i18next';
import { useFilters } from '../../state/filters';
import { SecondaryButton } from '../../ui/Button';
import { Notice } from '../../ui/StateViews';
import { formatAt } from './berlinTime';
import { focusWhenControl } from './focus';

/** Names the chosen date and time and offers a reset. Renders nothing while it is now. */
export function WhenNotice() {
  const { t, i18n } = useTranslation('when');
  const [{ at }, setFilters] = useFilters();
  if (at === null) return null;
  return (
    <Notice
      icon="calendar"
      action={
        <SecondaryButton
          inline
          compact
          onClick={() => {
            focusWhenControl();
            setFilters({ at: null });
          }}
        >
          {t('reset')}
        </SecondaryButton>
      }
    >
      {t('notice', { date: formatAt(at, i18n.language, 'full') })}
    </Notice>
  );
}

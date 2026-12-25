import { useState } from 'react';
import { useTranslation } from 'react-i18next';
import { useFilters } from '../../state/filters';
import { RowButton } from '../../ui/RowControls';
import { formatAt } from './berlinTime';
import { WHEN_CONTROL } from './focus';
import { WhenDialog } from './WhenDialog';

/** Shows the moment in use and opens the date and time picker. As wide as its container. */
export function WhenControl() {
  const { t, i18n } = useTranslation('when');
  const [{ at }] = useFilters();
  const [open, setOpen] = useState(false);
  return (
    <div {...{ [WHEN_CONTROL]: '' }}>
      <RowButton icon="calendar" accent={at !== null} onClick={() => setOpen(true)}>
        {at ? (
          <>
            <span className="visually-hidden">{t('moment')}:</span>{' '}
            {formatAt(at, i18n.language, 'medium')}
          </>
        ) : (
          t('now')
        )}
      </RowButton>
      {open && <WhenDialog onClose={() => setOpen(false)} />}
    </div>
  );
}

import { useTranslation } from 'react-i18next';
import { requestLocation, turnLocationOff, useLocationState } from '../../state/location';
import { RowButton } from '../../ui/RowControls';

/** Turns the location on or off. The button stays in place, so it keeps the focus. */
export function LocationControl() {
  const { t } = useTranslation('home');
  const { status } = useLocationState();
  const active = status === 'on' || status === 'locating';
  return (
    <RowButton
      icon="locate"
      accent={status === 'on'}
      onClick={() => (active ? turnLocationOff() : void requestLocation())}
    >
      {active ? t(`location.${status}`) : t('location.use')}
    </RowButton>
  );
}

import { useEffect, useId, useRef, useState, type SubmitEvent } from 'react';
import { useTranslation } from 'react-i18next';
import { useFilters } from '../../state/filters';
import { ButtonRow, PrimaryButton, SecondaryButton } from '../../ui/Button';
import { TextField } from '../../ui/TextField';
import {
  berlinTime,
  formatAt,
  isValidDate,
  isValidTime,
  MAX_DATE,
  MIN_DATE,
  nextSummerDay,
} from './berlinTime';
import styles from './When.module.css';

interface Props {
  /** The dialog is closed and the focus is back on the control that opened it, if it still exists. */
  onClose: (changed: boolean) => void;
}

/** The date and time picker. Render it to open it, and stop rendering it in `onClose`. */
export function WhenDialog({ onClose }: Props) {
  const { t, i18n } = useTranslation('when');
  const [{ at }, setFilters] = useFilters();
  const [now] = useState(() => berlinTime(new Date()));
  const [date, setDate] = useState((at ?? now).slice(0, 10));
  const [time, setTime] = useState((at ?? now).slice(11));
  const [checked, setChecked] = useState(false);
  const dialog = useRef<HTMLDialogElement>(null);
  const dateInput = useRef<HTMLInputElement>(null);
  const timeInput = useRef<HTMLInputElement>(null);
  const changed = useRef(false);
  const id = useId();
  const summer = nextSummerDay(now);

  useEffect(() => dialog.current?.showModal(), []);

  const choose = (value: string | null) => {
    changed.current = value !== at;
    if (changed.current) setFilters({ at: value });
    dialog.current?.close();
  };

  const submit = (event: SubmitEvent) => {
    event.preventDefault();
    setChecked(true);
    if (!isValidDate(date)) dateInput.current?.focus();
    else if (!isValidTime(time)) timeInput.current?.focus();
    else choose(`${date}T${time}`);
  };

  return (
    <dialog
      ref={dialog}
      className={styles.dialog}
      aria-labelledby={`${id}-title`}
      aria-describedby={`${id}-text`}
      closedby="any"
      onClose={() => onClose(changed.current)}
    >
      <h2 id={`${id}-title`} className={styles.title}>
        {t('title')}
      </h2>
      <p id={`${id}-text`} className={styles.text}>
        {t('explanation')}
      </p>
      <SecondaryButton icon="sun" onClick={() => choose(summer)}>
        {t('summerDay', { date: formatAt(summer, i18n.language, 'medium') })}
      </SecondaryButton>
      {at !== null && (
        <SecondaryButton icon="refresh" onClick={() => choose(null)}>
          {t('reset')}
        </SecondaryButton>
      )}
      <form className={styles.form} noValidate onSubmit={submit}>
        <div className={styles.fields}>
          <TextField
            ref={dateInput}
            type="date"
            label={t('date')}
            required
            min={MIN_DATE}
            max={MAX_DATE}
            value={date}
            onChange={(event) => setDate(event.target.value)}
            error={checked && !isValidDate(date) ? t('dateError') : undefined}
          />
          <TextField
            ref={timeInput}
            type="time"
            label={t('time')}
            required
            value={time}
            onChange={(event) => setTime(event.target.value.slice(0, 5))}
            error={checked && !isValidTime(time) ? t('timeError') : undefined}
          />
        </div>
        <ButtonRow>
          <PrimaryButton type="submit">{t('apply')}</PrimaryButton>
          <SecondaryButton onClick={() => dialog.current?.close()}>{t('cancel')}</SecondaryButton>
        </ButtonRow>
      </form>
    </dialog>
  );
}

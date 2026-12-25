import styles from './Spinner.module.css';

/** Decorative: pair it with text or `aria-busy`. */
export const Spinner = () => <span className={styles.spinner} aria-hidden="true" />;

import { useState, type ReactNode } from 'react';
import { useTranslation } from 'react-i18next';
import { FLAGS, type Flag, type SortOption } from '../../state/filters';
import { tagLabel, TAGS } from '../../state/tags';
import { BrandHeader, BrandWordmark } from '../../ui/Brand';
import { ButtonRow, IconButton, PrimaryButton, SecondaryButton, TextButton } from '../../ui/Button';
import { Card } from '../../ui/Card';
import { ComingSoon } from '../../ui/ComingSoon';
import { FilterPill } from '../../ui/FilterPill';
import { Icon, ICON_NAMES } from '../../ui/Icon';
import { InfoChip, InfoChips } from '../../ui/InfoChip';
import { OnboardingDots, OnboardingPage } from '../../ui/Onboarding';
import { DetailScaffold } from '../../ui/Page';
import { PlaceListTile } from '../../ui/PlaceListTile';
import { LanguageSwitch, TextSizeSwitch, ThemeSwitch } from '../../ui/PreferenceSwitches';
import { RatingButtons } from '../../ui/RatingButtons';
import { RowButton, RowControls, RowSelect } from '../../ui/RowControls';
import { SectionHeader } from '../../ui/SectionHeader';
import { ActionSettingRow, ToggleSettingRow } from '../../ui/SettingRow';
import { EmptyState, ErrorState, LoadingState, Notice } from '../../ui/StateViews';
import { STATUSES, StatusBadge } from '../../ui/StatusBadge';
import {
  CategoryGrid,
  CategoryTile,
  IconTile,
  TagDetailRow,
  TagIconTile,
  TagToggle,
} from '../../ui/Tag';
import { TextField } from '../../ui/TextField';
import { useToast } from '../../ui/Toast';
import { usePageTitle } from '../usePageTitle';
import styles from './GalleryPage.module.css';

const TYPE_STYLES = [
  'display-lg',
  'display-md',
  'headline-lg',
  'headline-md',
  'title-lg',
  'title-md',
  'body-lg',
  'body-md',
  'body-sm',
  'label-lg',
  'label-md',
  'label-sm',
];
const COLORS = [
  '--color-bg',
  '--color-surface',
  '--color-surface-high',
  '--color-border',
  '--color-border-control',
  '--color-text',
  '--color-text-muted',
  '--color-text-accent',
  '--color-accent',
  '--color-focus',
  '--color-blue',
  '--color-brand-red',
  '--status-approved',
  '--status-in-review',
  '--status-pending',
  '--status-error',
  ...TAGS.map(({ color }) => color),
  '--tag-other',
];
const TAG_NAMES = TAGS.map(({ name }) => name);

const toggled = <Item,>(items: Item[], item: Item) =>
  items.includes(item) ? items.filter((other) => other !== item) : [...items, item];

const nothing = () => undefined;

function Section({ name, children }: { name: string; children: ReactNode }) {
  const { t } = useTranslation('gallery');
  return (
    <section className={styles.section} aria-labelledby={`section-${name}`}>
      <SectionHeader id={`section-${name}`}>{t(`sections.${name}`)}</SectionHeader>
      {children}
    </section>
  );
}

/** Shows every component of `src/ui` in all its states. Linked from nowhere. */
export default function GalleryPage() {
  const { t } = useTranslation(['gallery', 'common']);
  const showToast = useToast();
  const [tags, setTags] = useState(['toilet']);
  const [flags, setFlags] = useState<Flag[]>(['openNow']);
  const [sort, setSort] = useState<SortOption>('distance');
  const [accessible, setAccessible] = useState(true);
  const [pets, setPets] = useState(false);
  const [step, setStep] = useState(1);
  usePageTitle(t('title'));

  return (
    <DetailScaffold title={t('title')}>
      <div className={styles.gallery}>
        <div className={styles.section}>
          <p>{t('intro')}</p>
          <div className={styles.switches}>
            <ThemeSwitch />
            <LanguageSwitch />
          </div>
        </div>

        <Section name="typography">
          <div className={styles.types}>
            {TYPE_STYLES.map((name) => (
              <p key={name} style={{ font: `var(--type-${name})` }}>
                {name}
              </p>
            ))}
          </div>
        </Section>

        <Section name="brand">
          <BrandWordmark size="lg" />
          <BrandWordmark />
          <BrandWordmark size="sm" />
          <BrandHeader to="/" />
        </Section>

        <Section name="colors">
          <ul className={styles.swatches}>
            {COLORS.map((color) => (
              <li key={color}>
                <span className={styles.swatch} style={{ background: `var(${color})` }} />
                <code>{color.replace(/^--(color-)?/, '')}</code>
              </li>
            ))}
          </ul>
        </Section>

        <Section name="icons">
          <ul className={styles.swatches}>
            {ICON_NAMES.map((name) => (
              <li key={name}>
                <Icon name={name} size={24} />
                <code>{name}</code>
              </li>
            ))}
          </ul>
          <div className={styles.line}>
            <IconTile icon="clock" />
            <IconTile icon="clock" muted />
            <IconTile icon="navigation" size="lg" />
          </div>
        </Section>

        <Section name="tags">
          <ul className={styles.swatches}>
            {TAG_NAMES.map((tag) => (
              <li key={tag}>
                <TagIconTile tag={tag} decorative />
                {tagLabel(tag, t)}
              </li>
            ))}
            <li>
              <TagIconTile tag="unregistered_tag" decorative />
              {t('sample.unknownTag')}
            </li>
          </ul>
        </Section>

        <Section name="categories">
          <CategoryGrid>
            {TAG_NAMES.map((tag) => (
              <CategoryTile
                key={tag}
                tag={tag}
                selected={tags.includes(tag)}
                onToggle={() => setTags(toggled(tags, tag))}
                note={tag === 'dog_bowl' ? t('common:noData') : undefined}
              />
            ))}
          </CategoryGrid>
        </Section>

        <Section name="tagToggles">
          <div className={styles.line}>
            {TAG_NAMES.map((tag) => (
              <TagToggle
                key={tag}
                tag={tag}
                selected={tags.includes(tag)}
                onToggle={() => setTags(toggled(tags, tag))}
              />
            ))}
          </div>
        </Section>

        <Section name="pills">
          <div className={styles.line}>
            {FLAGS.map((flag) => (
              <FilterPill
                key={flag}
                selected={flags.includes(flag)}
                onToggle={() => setFlags(toggled(flags, flag))}
              >
                {t(`sample.pills.${flag}`)}
              </FilterPill>
            ))}
          </div>
        </Section>

        <Section name="rows">
          <RowControls>
            <RowSelect
              icon="sort"
              label={t('sample.sortLabel')}
              options={[
                { value: 'distance', label: t('sample.sortDistance') },
                { value: 'rating', label: t('sample.sortRating') },
              ]}
              value={sort}
              onChange={setSort}
            />
            <RowButton to="/filters" icon="filters" accent>
              {t('sample.filters')}
            </RowButton>
          </RowControls>
          <RowControls>
            <RowSelect
              icon="sort"
              label={t('sample.sortLabel')}
              options={[
                { value: 'distance', label: t('sample.sortDistance'), disabled: true },
                { value: 'rating', label: t('sample.sortRating') },
              ]}
              value="rating"
              onChange={nothing}
            />
            <RowButton onClick={nothing} icon="filters">
              {t('sample.filtersNone')}
            </RowButton>
          </RowControls>
        </Section>

        <Section name="places">
          <ul className={styles.places}>
            <li>
              <PlaceListTile
                to="/places/1"
                name={t('sample.places.long')}
                tags={['toilet', 'baby_changing', 'wifi', 'drinking_water', 'cooling', 'dog_bowl']}
                distanceMeters={129}
                openNow
                updatedAt="2026-12-25T12:10:28Z"
              />
            </li>
            <li>
              <PlaceListTile
                to="/places/2"
                name={t('sample.places.short')}
                tags={['drinking_water']}
                distanceMeters={1240}
                openNow={false}
              />
            </li>
            <li>
              <PlaceListTile
                to="/places/3"
                name={t('sample.places.unknown')}
                tags={['cooling', 'wifi']}
                openNow={null}
                elevated
              />
            </li>
          </ul>
        </Section>

        <Section name="chips">
          <InfoChips>
            <InfoChip icon="pin">{t('sample.chips.distance')}</InfoChip>
            <InfoChip icon="clock" tone="positive">
              {t('sample.chips.open')}
            </InfoChip>
            <InfoChip icon="accessible" tone="positive">
              {t('sample.chips.accessible')}
            </InfoChip>
            <InfoChip icon="calendar" tone="info">
              {t('sample.chips.updated')}
            </InfoChip>
            <InfoChip icon="shieldCheck" tone="info">
              {t('sample.chips.owner')}
            </InfoChip>
            <InfoChip icon="paw" tone="negative">
              {t('sample.chips.noPets')}
            </InfoChip>
          </InfoChips>
        </Section>

        <Section name="tagDetails">
          <Card padding="row">
            <ul className={styles.divided}>
              <li>
                <TagDetailRow tag="device_charging" note={t('sample.note')} />
              </li>
              <li>
                <TagDetailRow tag="wifi" note={t('sample.wifiNote')} />
              </li>
              <li>
                <TagDetailRow tag="cooling" />
              </li>
            </ul>
          </Card>
        </Section>

        <Section name="rating">
          <RatingButtons likes={24} dislikes={2} />
        </Section>

        <Section name="buttons">
          <ButtonRow>
            <PrimaryButton
              href="https://www.openstreetmap.org/"
              target="_blank"
              icon="navigation"
              compact
            >
              {t('sample.directions')}
            </PrimaryButton>
            <SecondaryButton to="/map" icon="map" compact>
              {t('sample.viewOnMap')}
            </SecondaryButton>
          </ButtonRow>
          <ButtonRow>
            <ComingSoon>
              {(trigger) => (
                <SecondaryButton {...trigger} icon="edit" compact>
                  {t('sample.suggestEdit')}
                </SecondaryButton>
              )}
            </ComingSoon>
            <ComingSoon>
              {(trigger) => (
                <SecondaryButton {...trigger} icon="trash" compact>
                  {t('sample.suggestRemoval')}
                </SecondaryButton>
              )}
            </ComingSoon>
          </ButtonRow>
          <ButtonRow>
            <PrimaryButton disabled>{t('sample.disabled')}</PrimaryButton>
            <SecondaryButton disabled>{t('sample.disabled')}</SecondaryButton>
          </ButtonRow>
          <PrimaryButton loading>{t('sample.loading')}</PrimaryButton>
          <div className={styles.line}>
            <PrimaryButton inline icon="addPlace">
              {t('common:nav.suggest')}
            </PrimaryButton>
            <TextButton inline>{t('sample.later')}</TextButton>
            <IconButton icon="locate" label={t('sample.iconButton')} />
          </div>
        </Section>

        <Section name="cards">
          <Card>
            <p className={styles.cardTitle}>{t('sample.cardTitle')}</p>
            <p>{t('sample.cardText')}</p>
          </Card>
          <Card elevated onClick={nothing}>
            {t('sample.cardAction')}
          </Card>
        </Section>

        <Section name="settings">
          <ToggleSettingRow
            icon="accessible"
            title={t('sample.accessible')}
            description={t('sample.accessibleText')}
            checked={accessible}
            onChange={setAccessible}
          />
          <ToggleSettingRow
            icon="paw"
            title={t('sample.pets')}
            description={t('sample.petsText')}
            checked={pets}
            onChange={setPets}
          />
          <ToggleSettingRow
            icon="lock"
            title={t('sample.switchDisabled')}
            checked
            onChange={nothing}
            disabled
          />
          <ActionSettingRow
            icon="database"
            title={t('sample.link')}
            description={t('sample.linkText')}
            to="/settings"
          />
          <ComingSoon>
            {(trigger) => <ActionSettingRow {...trigger} icon="user" title={t('sample.soon')} />}
          </ComingSoon>
          <ActionSettingRow
            icon="pinOff"
            title={t('sample.actionDisabled')}
            description={t('sample.actionDisabledText')}
            trailing={null}
            onClick={nothing}
            disabled
          />
        </Section>

        <Section name="segments">
          <ThemeSwitch />
          <LanguageSwitch />
          <TextSizeSwitch />
        </Section>

        <Section name="fields">
          <TextField
            label={t('sample.name')}
            placeholder={t('sample.namePlaceholder')}
            hint={t('sample.nameHint')}
          />
          <TextField
            label={t('sample.email')}
            type="email"
            defaultValue="jane@example"
            error={t('sample.emailError')}
          />
          <TextField label={t('sample.date')} type="date" defaultValue="2027-07-15" />
          <TextField label={t('sample.fieldDisabled')} disabled />
        </Section>

        <Section name="badges">
          <div className={styles.line}>
            {STATUSES.map((status) => (
              <StatusBadge key={status} status={status} />
            ))}
          </div>
        </Section>

        <Section name="notices">
          <Notice
            icon="calendar"
            action={
              <SecondaryButton inline compact>
                {t('sample.reset')}
              </SecondaryButton>
            }
          >
            {t('sample.notice')}
          </Notice>
          <Notice
            tone="error"
            action={
              <SecondaryButton inline compact icon="refresh">
                {t('common:retry')}
              </SecondaryButton>
            }
          >
            {t('sample.stale')}
          </Notice>
        </Section>

        <Section name="messages">
          <ButtonRow>
            <SecondaryButton onClick={() => showToast({ message: t('sample.toast') })}>
              {t('sample.toastButton')}
            </SecondaryButton>
            <SecondaryButton
              onClick={() =>
                showToast({
                  message: t('sample.toastMessage'),
                  action: { label: t('sample.undo'), onClick: nothing },
                })
              }
            >
              {t('sample.toastActionButton')}
            </SecondaryButton>
          </ButtonRow>
        </Section>

        <Section name="states">
          <Card>
            <LoadingState message={t('sample.loadingText')} />
          </Card>
          <Card>
            <ErrorState message={t('sample.error')} onRetry={nothing} />
          </Card>
          <Card>
            <EmptyState message={t('sample.empty')} icon="searchOff">
              <SecondaryButton inline icon="close">
                {t('sample.clear')}
              </SecondaryButton>
            </EmptyState>
          </Card>
          <Card>
            <EmptyState message={t('sample.emptyPlain')} />
          </Card>
        </Section>

        <Section name="onboarding">
          <Card>
            <div className={styles.section}>
              <OnboardingPage
                art={
                  <span className={styles.art}>
                    <Icon name="pin" size={96} />
                  </span>
                }
                titleAs="h3"
                title={t('sample.onboardingTitle')}
                subtitle={t('sample.onboardingText')}
                features={[
                  { icon: 'navigation', title: t('sample.nearby'), text: t('sample.nearbyText') },
                  { icon: 'sort', title: t('sample.closest'), text: t('sample.closestText') },
                ]}
                primary={{ label: t('sample.loading'), onClick: () => setStep((step % 3) + 1) }}
                secondary={{ label: t('sample.later'), onClick: () => setStep(1) }}
              />
              <OnboardingDots current={step} total={3} />
            </div>
          </Card>
        </Section>
      </div>
    </DetailScaffold>
  );
}

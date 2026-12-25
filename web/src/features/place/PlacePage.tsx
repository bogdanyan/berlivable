import { useQuery } from '@tanstack/react-query';
import { useState, type ReactNode } from 'react';
import { useTranslation } from 'react-i18next';
import { useParams } from 'react-router';
import { ApiError, getClusters, getPlace, type PlaceDetail } from '../../api/client';
import { usePageTitle } from '../../app/usePageTitle';
import { serializeFilters, useFilters } from '../../state/filters';
import { useLocationState } from '../../state/location';
import { ButtonRow, PrimaryButton, SecondaryButton } from '../../ui/Button';
import { Card } from '../../ui/Card';
import { ComingSoon } from '../../ui/ComingSoon';
import { formatDate, formatDistance } from '../../ui/format';
import { Icon } from '../../ui/Icon';
import { InfoChip, InfoChips } from '../../ui/InfoChip';
import { DetailScaffold } from '../../ui/Page';
import { RatingButtons } from '../../ui/RatingButtons';
import { SectionHeader } from '../../ui/SectionHeader';
import { EmptyState, ErrorState, LoadingState, Notice } from '../../ui/StateViews';
import { TagDetailRow } from '../../ui/Tag';
import { ExternalLink, LicenceName } from '../settings/ExternalLink';
import { Fact, Facts } from '../settings/Facts';
import { DATASETS, licenceOf } from '../settings/sources';
import { distanceMeters } from './distance';
import { formatAt, formatMonth, formatRange, formatTime, formatWeekday } from './formatHours';
import { isInSeason, isOpenAt, localMoment, weeklyHours, type Hours } from './openState';
import { useNow } from './useNow';
import styles from './PlacePage.module.css';

const MAX_ID = 2 ** 31 - 1;
/** Every place so far is in the one Berlin cluster. Used until the API names the timezone. */
const DEFAULT_TIMEZONE = 'Europe/Berlin';
const TRUSTED_MIN_NET_LIKES = 3;

/** `null` for an address the API cannot have, so that no request is sent. */
function parseId(value: string | undefined): number | null {
  if (!value || !/^[1-9]\d*$/.test(value)) return null;
  const id = Number(value);
  return id <= MAX_ID ? id : null;
}

export function PlacePage() {
  const { t } = useTranslation('place');
  const id = parseId(useParams().id);
  const [filters] = useFilters();
  const { data, error, isFetching, refetch } = useQuery({
    queryKey: ['place', id],
    queryFn: ({ signal }) => getPlace(id as number, signal),
    enabled: id !== null,
    // Without a connection the request fails visibly instead of waiting.
    networkMode: 'always',
  });
  const missing = id === null || (error instanceof ApiError && error.status === 404);
  const place = missing ? undefined : data;
  const title = missing ? t('notFound.title') : (place?.name ?? t('title'));
  usePageTitle(title);

  let content: ReactNode;
  if (missing) {
    content = (
      <EmptyState message={t('notFound.text')} icon="searchOff">
        <PrimaryButton
          inline
          to={{ pathname: '/', search: serializeFilters(filters).toString() }}
          icon="home"
        >
          {t('notFound.home')}
        </PrimaryButton>
      </EmptyState>
    );
  } else if (place) {
    content = (
      <div className={styles.page}>
        {error && (
          <Notice
            tone="error"
            action={
              <SecondaryButton
                inline
                compact
                icon="refresh"
                loading={isFetching}
                onClick={() => void refetch()}
              >
                {t('common:retry')}
              </SecondaryButton>
            }
          >
            {t('stale')}
          </Notice>
        )}
        <PlaceContent key={place.id} place={place} />
      </div>
    );
  } else if (error) {
    content = <ErrorState message={t('error')} onRetry={() => void refetch()} />;
  } else {
    content = <LoadingState />;
  }

  return (
    <DetailScaffold title={title} titleLang={place && 'de'}>
      {content}
    </DetailScaffold>
  );
}

function Section({ name, children }: { name: string; children: ReactNode }) {
  const { t } = useTranslation('place');
  return (
    <section className={styles.section} aria-labelledby={`place-${name}`}>
      <SectionHeader id={`place-${name}`}>{t(`sections.${name}`)}</SectionHeader>
      {children}
    </section>
  );
}

function PlaceContent({ place }: { place: PlaceDetail }) {
  const { t, i18n } = useTranslation(['place', 'common']);
  const language = i18n.language;
  const [filters] = useFilters();
  const { position } = useLocationState();
  const now = useNow();
  const clusters = useQuery({
    queryKey: ['clusters'],
    queryFn: ({ signal }) => getClusters(signal),
    staleTime: Infinity,
  });
  const timezone =
    clusters.data?.find(({ id }) => id === place.cluster_id)?.timezone ?? DEFAULT_TIMEZONE;
  const moment = localMoment(filters.at, now, timezone);
  const open = isOpenAt(place, moment);

  const [lon, lat] = place.coordinates;
  const mapSearch = serializeFilters(filters);
  mapSearch.set('place', String(place.id));

  const openText = () => {
    if (open === null) return t('common:open.unknown');
    if (!filters.at) return t(open ? 'common:open.yes' : 'common:open.no');
    return t(open ? 'openAt' : 'closedAt', { date: formatAt(filters.at, language) });
  };

  return (
    <>
      <div className={styles.section}>
        {place.description && (
          <p lang="de" className={styles.description}>
            {place.description}
          </p>
        )}
        {place.address && (
          <p className={styles.address}>
            <Icon name="pin" />
            <span lang="de">{place.address}</span>
          </p>
        )}
      </div>

      <InfoChips>
        {position && (
          <InfoChip icon="navigation">
            {formatDistance(distanceMeters(position, place.coordinates), language)}
          </InfoChip>
        )}
        <InfoChip icon="clock" tone={open === null ? 'neutral' : open ? 'positive' : 'negative'}>
          {openText()}
        </InfoChip>
        <InfoChip icon="calendar" tone="info">
          {t('common:updated', { date: formatDate(place.updated_at, language) })}
        </InfoChip>
        {/* The data cannot tell "no" from "not stated", so only a "yes" is shown. */}
        {place.is_accessible && (
          <InfoChip icon="accessible" tone="positive">
            {t('flags.accessible')}
          </InfoChip>
        )}
        {place.is_pet_allowed && (
          <InfoChip icon="paw" tone="positive">
            {t('flags.petFriendly')}
          </InfoChip>
        )}
        {place.is_owner_verified && (
          <InfoChip icon="shieldCheck" tone="info">
            {t('flags.ownerSubmitted')}
          </InfoChip>
        )}
        {place.likes - place.dislikes >= TRUSTED_MIN_NET_LIKES && (
          <InfoChip icon="award" tone="info">
            {t('flags.trusted')}
          </InfoChip>
        )}
      </InfoChips>

      <ButtonRow>
        <PrimaryButton
          href={`https://www.google.com/maps/dir/?api=1&destination=${lat},${lon}`}
          target="_blank"
          rel="noopener noreferrer"
          icon="navigation"
          compact
        >
          {t('directions')}
          <span className="visually-hidden">{t('directionsNote')}</span>
        </PrimaryButton>
        <SecondaryButton to={{ pathname: '/map', search: mapSearch.toString() }} icon="map" compact>
          {t('viewOnMap')}
        </SecondaryButton>
      </ButtonRow>

      {place.tags.length > 0 && (
        <Section name="tags">
          <Card padding="row">
            <ul role="list" className={styles.divided}>
              {place.tags.map(({ name, description }) => (
                <li key={name}>
                  <TagDetailRow tag={name} note={description} noteLang="de" />
                </li>
              ))}
            </ul>
          </Card>
        </Section>
      )}

      <Section name="visit">
        <Card padding="row">
          <Facts>
            <Fact term={t('season.label')}>
              {seasonText(place, language) ?? t('season.allYear')}
              {!isInSeason(place, moment.month) && ` (${t('season.outside')})`}
            </Fact>
            <Fact term={t('hours.label')}>
              <OpeningHours schedule={place.schedule} />
            </Fact>
            <Fact term={t('fees.label')}>
              <Fees text={place.fees_desc} />
            </Fact>
          </Facts>
        </Card>
      </Section>

      <Section name="improve">
        <ButtonRow>
          <ComingSoon>
            {(trigger) => (
              <SecondaryButton {...trigger} icon="edit" compact>
                {t('suggestEdit')}
              </SecondaryButton>
            )}
          </ComingSoon>
          <ComingSoon>
            {(trigger) => (
              <SecondaryButton {...trigger} icon="trash" compact>
                {t('suggestRemoval')}
              </SecondaryButton>
            )}
          </ComingSoon>
        </ButtonRow>
      </Section>

      <Section name="rating">
        <RatingButtons likes={place.likes} dislikes={place.dislikes} />
      </Section>

      {place.images_urls.length > 0 && (
        <Section name="photos">
          <ul role="list" className={styles.photos}>
            {place.images_urls.map((url, index) => (
              <li key={url}>
                <Photo
                  url={url}
                  alt={t('photo.alt', { number: index + 1, total: place.images_urls.length })}
                />
              </li>
            ))}
          </ul>
        </Section>
      )}

      <Section name="source">
        <SourceCard source={place.source ?? null} />
      </Section>
    </>
  );
}

function seasonText(place: PlaceDetail, language: string): string | null {
  const { season_start_month: start, season_end_month: end } = place;
  if (start === null || end === null) return null;
  return formatRange(formatMonth(start, language), formatMonth(end, language));
}

function OpeningHours({ schedule }: Pick<PlaceDetail, 'schedule'>) {
  const { t, i18n } = useTranslation('place');
  if (schedule.length === 0) return t('hours.unknown');
  const groups = weeklyHours(schedule);
  const text = (hours: Hours) => {
    if (typeof hours === 'string') return t(`hours.${hours}`);
    return hours
      .map(({ open, close }) =>
        formatRange(formatTime(open, i18n.language), formatTime(close, i18n.language)),
      )
      .join(', ');
  };
  const [first] = groups;
  if (groups.length === 1 && first?.hours === 'allDay') return t('hours.always');
  return (
    <ul role="list" className={styles.hours}>
      {groups.map(({ from, to, hours }) => (
        <li key={from}>
          <span>
            {groups.length === 1
              ? t('hours.daily')
              : formatRange(formatWeekday(from, i18n.language), formatWeekday(to, i18n.language))}
          </span>{' '}
          <span>{text(hours)}</span>
        </li>
      ))}
    </ul>
  );
}

function Fees({ text }: { text: string | null }) {
  const { t } = useTranslation('place');
  if (!text) return t('fees.unknown');
  // The import writes this one word itself; everything else is the publisher's text.
  if (text === 'Kostenlos') return t('fees.free');
  return <span lang="de">{text}</span>;
}

function Photo({ url, alt }: { url: string; alt: string }) {
  const { t } = useTranslation('place');
  const [failed, setFailed] = useState(false);
  if (failed) return <p className={styles.note}>{t('photo.failed')}</p>;
  return <img src={url} alt={alt} loading="lazy" onError={() => setFailed(true)} />;
}

function SourceCard({ source }: { source: NonNullable<PlaceDetail['source']> | null }) {
  const { t } = useTranslation('place');
  if (!source) {
    return (
      <Card>
        <p>{t('source.community')}</p>
        <p className={styles.note}>{t('source.communityText')}</p>
      </Card>
    );
  }
  const dataset = DATASETS.find(({ key }) => key === source.key);
  const licence = source.licence ? licenceOf(source.licence) : null;
  return (
    <Card padding="row">
      <Facts>
        <Fact term={t('source.dataset')}>
          {dataset ? (
            <ExternalLink href={dataset.url} lang="de">
              {source.name}
            </ExternalLink>
          ) : (
            <span lang="de">{source.name}</span>
          )}
        </Fact>
        {licence && (
          <Fact term={t('source.licence')}>
            <LicenceName licence={licence} />
          </Fact>
        )}
        {source.attribution && (
          <Fact term={t('source.attribution')}>
            <span lang="de">{source.attribution}</span>
          </Fact>
        )}
        {source.has_community_edits && (
          <Fact term={t('source.community')}>{t('source.edited')}</Fact>
        )}
      </Facts>
    </Card>
  );
}

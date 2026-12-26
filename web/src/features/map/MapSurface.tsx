import 'maplibre-gl/dist/maplibre-gl.css';
import { useCallback, useEffect, useEffectEvent, useRef, useState } from 'react';
import { useTranslation } from 'react-i18next';
import { useLocation, useSearchParams } from 'react-router';
import { serializeFilters, useFilters, type Position } from '../../state/filters';
import { isApproximate, isRough, requestLocation, useLocationState } from '../../state/location';
import { tagLabel } from '../../state/tags';
import { useTheme } from '../../theme/theme';
import { SecondaryButton } from '../../ui/Button';
import { Icon, type IconName } from '../../ui/Icon';
import { PlaceListTile } from '../../ui/PlaceListTile';
import { Spinner } from '../../ui/Spinner';
import { Notice } from '../../ui/StateViews';
import { useToast } from '../../ui/Toast';
import { Attribution } from './Attribution';
import type { BaseMap } from './baseMap';
import { MapController } from './mapController';
import styles from './MapSurface.module.css';
import {
  atPosition,
  findPlace,
  flagKey,
  isCounts,
  isNearCity,
  LOCATION_ZOOM,
  parsePlaceId,
  PLACE_ZOOM,
  type Camera,
  type View,
} from './requests';
import { useEmptyReason, useMapSearch } from './useMapSearch';
import { useSelectedPlace } from './useSelectedPlace';

/** The last view of this visit. Going back to the same history entry restores it exactly. */
let last: { key: string; camera: Camera } | null = null;

interface MapButtonProps {
  label: string;
  icon: IconName;
  busy?: boolean;
  onClick: () => void;
}

const MapButton = ({ label, icon, busy, onClick }: MapButtonProps) => (
  <button
    type="button"
    className={styles.button}
    aria-label={label}
    title={label}
    aria-busy={busy || undefined}
    onClick={onClick}
  >
    {busy ? <Spinner /> : <Icon name={icon} size={22} />}
  </button>
);

/** Zooms out only for a rough position, so that it does not look exact. */
function centre(map: MapController, position: Position, accuracy: number | null) {
  const camera = atPosition(position, accuracy);
  const zoom = isRough(accuracy) ? camera.zoom : Math.max(map.camera.zoom, LOCATION_ZOOM);
  map.moveTo({ ...camera, zoom });
}

export default function MapSurface() {
  const { t, i18n } = useTranslation(['map', 'common']);
  const theme = useTheme();
  const showToast = useToast();
  const { key } = useLocation();
  const [params, setParams] = useSearchParams();
  const [filters, update] = useFilters();
  const { status, position, accuracy } = useLocationState();
  const placeId = parsePlaceId(params.get('place'));

  const surface = useRef<HTMLDivElement>(null);
  const container = useRef<HTMLDivElement>(null);
  const card = useRef<HTMLDivElement>(null);
  const controller = useRef<MapController | null>(null);
  const [view, setView] = useState<View | null>(null);
  const [base, setBase] = useState<BaseMap | null>(null);

  const [opening] = useState(() => {
    const back = last?.key === key;
    const known = position && isNearCity(position) ? atPosition(position, accuracy) : null;
    const camera = back || placeId === null ? (last?.camera ?? known) : null;
    return {
      centred: back ? placeId : null,
      camera,
      /** A better position may still replace the one the map opens on. */
      settled: camera !== null && !(camera === known && status === 'locating'),
    };
  });
  /** The place the camera has already dealt with. Only a new one from outside is centred. */
  const centred = useRef(opening.centred);
  /** The map opens on the location once, also when it is found or improved a moment later. */
  const opened = useRef(opening.settled || placeId !== null);
  /** The locate button is searching: the camera follows each better position. */
  const following = useRef(false);
  const focusCard = useRef(false);

  const search = useMapSearch(filters, view);
  const places = search.data && !isCounts(search.data) ? search.data : undefined;
  const selected = useSelectedPlace(placeId, filters.at, position, findPlace(places, placeId));
  const empty = search.inView === 0;
  const reason = useEmptyReason(filters, view, empty);

  const select = useCallback(
    (id: number | null) => {
      centred.current = id;
      setParams(
        (current) => {
          const next = new URLSearchParams(current);
          if (id === null) next.delete('place');
          else next.set('place', String(id));
          return next;
        },
        { replace: true },
      );
    },
    [setParams],
  );

  const onSelect = useEffectEvent((id: number | null, byKeyboard: boolean) => {
    if (id === placeId) return;
    focusCard.current = byKeyboard;
    select(id);
  });
  const currentTheme = useEffectEvent(() => theme);
  const remember = useEffectEvent((camera: Camera) => {
    last = { key, camera };
  });

  useEffect(() => {
    if (!container.current) return;
    const map = new MapController(container.current, {
      theme: currentTheme(),
      camera: opening.camera,
      onView: setView,
      onSelect: (id, byKeyboard) => onSelect(id, byKeyboard),
      onBaseMap: setBase,
    });
    controller.current = map;
    return () => {
      remember(map.camera);
      map.destroy();
      controller.current = null;
      // A map built again, as in React's strict mode, has to be centred again.
      centred.current = opening.centred;
    };
  }, [opening]);

  useEffect(() => controller.current?.setTheme(theme), [theme]);
  useEffect(() => controller.current?.setLabel(t('canvas')), [t]);
  useEffect(() => {
    if (search.data) controller.current?.setData(search.data);
  }, [search.data]);

  const { coordinates, place } = selected;
  useEffect(() => {
    controller.current?.setSelected(placeId, coordinates);
    if (placeId === null) centred.current = null;
    if (placeId === null || !coordinates || centred.current === placeId) return;
    centred.current = placeId;
    const [lon = 0, lat = 0] = coordinates;
    controller.current?.moveTo({ center: [lon, lat], zoom: PLACE_ZOOM }, false);
  }, [placeId, coordinates]);

  useEffect(() => {
    controller.current?.setPosition(position, accuracy);
    const map = controller.current;
    if (map && position && following.current && !map.touched) centre(map, position, accuracy);
    if (!position || opened.current) return;
    opened.current = status !== 'locating';
    if (controller.current?.touched || !isNearCity(position)) return;
    controller.current?.moveTo(atPosition(position, accuracy), false);
  }, [position, accuracy, status]);

  useEffect(() => {
    if (!place || !focusCard.current) return;
    focusCard.current = false;
    card.current?.querySelector('a')?.focus();
  }, [place]);

  const recenter = async () => {
    const map = controller.current;
    if (!map) return;
    opened.current = true;
    following.current = true;
    map.touched = false;
    if (position) centre(map, position, accuracy);
    const found = await requestLocation();
    // Another tap replaced this request, or the page was left.
    if (found.status === 'locating' || controller.current !== map) return;
    following.current = false;
    if (found.position && !map.touched) centre(map, found.position, found.accuracy);
    if (isApproximate(found)) showToast({ message: t('location.approximate') });
    else if (found.status === 'denied' || found.status === 'unavailable') {
      showToast({ message: t(`location.${found.status}`) });
    }
  };

  const close = () => {
    select(null);
    controller.current?.focus();
  };

  const onEscape = useEffectEvent((event: KeyboardEvent) => {
    if (event.key !== 'Escape' || document.querySelector('dialog[open]')) return;
    // Escape in the list, the filters or a message is not meant for the map.
    const target = event.target as Node;
    if (target === document.body || surface.current?.contains(target)) close();
  });
  useEffect(() => {
    if (placeId === null) return;
    const listener = (event: KeyboardEvent) => onEscape(event);
    document.addEventListener('keydown', listener);
    return () => document.removeEventListener('keydown', listener);
  }, [placeId]);

  const active = [
    ...filters.tags.map((tag) => tagLabel(tag, t)),
    ...filters.flags.map((flag) => t(flagKey(flag, filters.at))),
  ];
  const number = (value: number) => new Intl.NumberFormat(i18n.language).format(value);
  const inView =
    search.data && search.inView !== null
      ? t(isCounts(search.data) ? 'inViewAbout' : 'inView', { number: number(search.inView) })
      : null;

  return (
    <div ref={surface} className={styles.surface}>
      <div ref={container} className={styles.canvas} />

      <div className={styles.notices}>
        {search.failed && (
          <Notice
            tone="error"
            action={
              <SecondaryButton inline compact icon="refresh" onClick={search.retry}>
                {t('common:retry')}
              </SecondaryButton>
            }
          >
            {t('failed')}
          </Notice>
        )}
        {search.partial && <Notice>{t('partial')}</Notice>}
        {base === 'none' && <Notice>{t('noBaseMap')}</Notice>}
        {empty && (
          <Notice
            icon="searchOff"
            action={
              reason.closed > 0 ? (
                <SecondaryButton
                  inline
                  compact
                  onClick={() =>
                    update({ flags: filters.flags.filter((flag) => flag !== 'openNow') })
                  }
                >
                  {t('empty.showClosed')}
                </SecondaryButton>
              ) : (
                active.length > 0 && (
                  <SecondaryButton inline compact onClick={() => update({ tags: [], flags: [] })}>
                    {t('empty.reset')}
                  </SecondaryButton>
                )
              )
            }
          >
            <p>
              {active.length > 0
                ? t('empty.filtered', {
                    filters: active.join(', '),
                  })
                : t('empty.plain')}
            </p>
            {reason.noData && <p>{t('common:noData')}</p>}
            {reason.closed > 0 && <p>{t('empty.closed', { number: number(reason.closed) })}</p>}
          </Notice>
        )}
        {search.loading && (
          <p className={styles.loading}>
            <Spinner />
            {t('common:loading')}
          </p>
        )}
      </div>
      <p role="status" className="visually-hidden">
        {inView}
      </p>

      <div className={styles.bottom}>
        <div className={styles.buttons}>
          <MapButton
            label={t('zoomIn')}
            icon="plus"
            onClick={() => controller.current?.zoomBy(1)}
          />
          <MapButton
            label={t('zoomOut')}
            icon="minus"
            onClick={() => controller.current?.zoomBy(-1)}
          />
          <MapButton
            label={t('recenter')}
            icon="locate"
            busy={status === 'locating'}
            onClick={() => void recenter()}
          />
        </div>
        {placeId !== null && (
          <div ref={card} role="group" aria-label={t('selected.label')} className={styles.card}>
            <div className={styles.cardContent} aria-live="polite">
              {place ? (
                <PlaceListTile
                  elevated
                  to={{
                    pathname: `/places/${placeId}`,
                    search: serializeFilters(filters).toString(),
                  }}
                  name={place.properties.name}
                  tags={place.properties.tags}
                  distanceMeters={place.properties.distance_meters}
                  openNow={place.properties.is_open_now ?? null}
                  updatedAt={place.properties.updated_at}
                />
              ) : selected.gone ? (
                <Notice icon="pinOff">{t('selected.gone')}</Notice>
              ) : selected.failed ? (
                <Notice
                  tone="error"
                  action={
                    <SecondaryButton inline compact icon="refresh" onClick={selected.retry}>
                      {t('common:retry')}
                    </SecondaryButton>
                  }
                >
                  {t('selected.failed')}
                </Notice>
              ) : (
                <p className={styles.loading}>
                  <Spinner />
                  {t('common:loading')}
                </p>
              )}
            </div>
            <MapButton label={t('selected.close')} icon="close" onClick={close} />
          </div>
        )}
        <Attribution base={base} />
      </div>
    </div>
  );
}

import type { Feature, Point as PointGeometry } from 'geojson';
import {
  Map as MapLibreMap,
  setWorkerUrl,
  type GeoJSONSource,
  type MapGeoJSONFeature,
  type PointLike,
  type SymbolLayerSpecification,
} from 'maplibre-gl';
import workerUrl from 'maplibre-gl/dist/maplibre-gl-worker.mjs?url';
import type { Bbox, Position } from '../../state/filters';
import type { Theme } from '../../theme/theme';
import { loadBaseMap, plainStyle, type BaseMap } from './baseMap';
import { bubbleImage, PIN, pinImage, PIXEL_RATIO, positionImage, token } from './markers';
import {
  bubbleZoom,
  circleAround,
  CITY,
  isCounts,
  pickPlace,
  type Camera,
  type Hit,
  type MapData,
  type View,
} from './requests';

// MapLibre looks for its worker beside its own file, which bundling moves.
setWorkerUrl(workerUrl);

const MAX_ZOOM = 19;
const MIN_ZOOM = 6;
/** Added around a tap. Together with the size of a pin it makes a target of at least 44 px. */
const TAP_MARGIN = 10;
/** The same for Enter, which picks what is nearest to the middle. */
const KEY_MARGIN = 60;
/** Height that the preview card can cover. */
const CARD_HEIGHT = 170;
const LAYERS = ['counts', 'clusters', 'places', 'selected'] as const;
const SOURCES = ['accuracy', 'me', 'counts', 'places', 'selected'] as const;
type SourceId = (typeof SOURCES)[number];
type Point = Feature<PointGeometry>;

const point = (coordinates: number[], properties: Point['properties'] = {}): Point => ({
  type: 'Feature',
  geometry: { type: 'Point', coordinates },
  properties,
});

const positionOf = (feature: MapGeoJSONFeature) =>
  (feature.geometry as PointGeometry).coordinates as [number, number];

interface Options {
  theme: Theme;
  /** `null` opens on the whole city. */
  camera: Camera | null;
  onView: (view: View) => void;
  onSelect: (id: number | null, byKeyboard: boolean) => void;
  onBaseMap: (base: BaseMap) => void;
}

/**
 * Everything that touches MapLibre. A style change drops all sources and layers, so their content
 * is kept here and added again with each style.
 */
export class MapController {
  private readonly map: MapLibreMap;
  private readonly content: Record<SourceId, Feature[]> = {
    accuracy: [],
    me: [],
    counts: [],
    places: [],
    selected: [],
  };
  private selectedId: number | null = null;
  private theme: Theme;
  private base: BaseMap | null = null;
  private baseHasTiles = false;
  private styleRequest = 0;
  private removed = false;
  /** The person moved the map, so nothing else may move it unasked. */
  touched = false;

  constructor(
    container: HTMLElement,
    private readonly options: Options,
  ) {
    this.theme = options.theme;
    const map = new MapLibreMap({
      container,
      style: this.plain(),
      ...(options.camera ?? { bounds: CITY, fitBoundsOptions: { padding: 12 } }),
      minZoom: MIN_ZOOM,
      maxZoom: MAX_ZOOM,
      renderWorldCopies: false,
      // Shown by `Attribution`.
      attributionControl: false,
      dragRotate: false,
      touchPitch: false,
    });
    this.map = map;
    map.touchZoomRotate.disableRotation();
    map.keyboard.disableRotation();
    map.setMissingStyleImageResolver((name) => {
      const image = bubbleImage(name);
      if (image && !map.hasImage(name)) map.addImage(name, image, { pixelRatio: PIXEL_RATIO });
    });
    map.on('style.load', () => this.addContent());
    map.on('moveend', () => this.reportView());
    map.on('movestart', (event) => {
      if (event.originalEvent) this.touched = true;
    });
    map.on('click', ({ point: { x, y } }) => void this.tap([x, y], TAP_MARGIN, false));
    map.on('mousemove', ({ point: { x, y } }) => {
      map.getCanvas().style.cursor = this.featuresAt([x, y], 0).length > 0 ? 'pointer' : '';
    });
    map.on('data', (event) => {
      if (event.dataType !== 'source' || !('tile' in event) || this.isOwn(event.sourceId)) return;
      const tile = event.tile as { state?: string } | undefined;
      if (tile?.state === 'loaded') this.baseHasTiles = true;
    });
    map.on('error', (event) => {
      console.warn('Map', event.error.message);
      const { sourceId } = event as unknown as { sourceId?: string };
      // The style loaded but its tiles do not. Single gaps later are not worth a new style.
      if (sourceId && !this.isOwn(sourceId) && !this.baseHasTiles && this.base === 'main') {
        void this.loadStyle('fallback');
      }
    });
    map.getCanvas().addEventListener('keydown', (event) => {
      if (event.key !== 'Enter') return;
      event.preventDefault();
      const { x, y } = map.project(map.getCenter());
      void this.tap([x, y], KEY_MARGIN, true);
    });
    this.reportView();
    void this.loadStyle('main');
  }

  destroy() {
    this.removed = true;
    this.map.remove();
  }

  get camera(): Camera {
    const { lng, lat } = this.map.getCenter();
    return { center: [lng, lat], zoom: this.map.getZoom() };
  }

  setLabel(label: string) {
    this.map.getCanvas().setAttribute('aria-label', label);
  }

  focus() {
    this.map.getCanvas().focus();
  }

  setTheme(theme: Theme) {
    if (theme === this.theme) return;
    this.theme = theme;
    void this.loadStyle('main');
  }

  /** Only one of the two sources holds data at a time. */
  setData(data: MapData) {
    const counts = isCounts(data);
    this.put(
      'counts',
      counts
        ? data.cells.map(({ count, centroid, bbox }) =>
            point(centroid, { count, bbox: JSON.stringify(bbox) }),
          )
        : [],
    );
    this.put(
      'places',
      counts ? [] : data.features.map(({ id, geometry }) => point(geometry.coordinates, { id })),
    );
  }

  /** The selected place has its own source: a cluster or a filter may hide it in the others. */
  setSelected(id: number | null, coordinates?: number[]) {
    this.selectedId = id;
    this.put('selected', id !== null && coordinates ? [point(coordinates, { id })] : []);
  }

  /** `accuracy` in metres is drawn as a circle around the dot. */
  setPosition(position: Position | null, accuracy: number | null) {
    const ring = position && accuracy ? [circleAround(position, accuracy)] : null;
    this.put(
      'accuracy',
      ring
        ? [{ type: 'Feature', geometry: { type: 'Polygon', coordinates: ring }, properties: {} }]
        : [],
    );
    this.put('me', position ? [point([position.lon, position.lat])] : []);
  }

  zoomBy(levels: number) {
    this.touched = true;
    this.map.easeTo({ zoom: this.map.getZoom() + levels });
  }

  /** MapLibre leaves out the animation when the system asks for less motion. */
  moveTo({ center, zoom }: Camera, animate = true) {
    if (animate) this.map.easeTo({ center, zoom });
    else this.map.jumpTo({ center, zoom });
  }

  private isOwn(sourceId: string) {
    return SOURCES.some((id) => id === sourceId);
  }

  private reportView() {
    const bounds = this.map.getBounds();
    const bbox: Bbox = [bounds.getWest(), bounds.getSouth(), bounds.getEast(), bounds.getNorth()];
    this.options.onView({ bbox, zoom: this.map.getZoom() });
  }

  private plain() {
    const styles = getComputedStyle(document.documentElement);
    return plainStyle(styles.getPropertyValue('--color-surface-high').trim());
  }

  private async loadStyle(first: 'main' | 'fallback') {
    const request = ++this.styleRequest;
    const { base, style } = await loadBaseMap(this.theme, first);
    // The theme changed again, or the page was left.
    if (this.removed || request !== this.styleRequest) return;
    this.base = base;
    this.baseHasTiles = false;
    this.map.setStyle(style ?? this.plain(), { diff: false });
    this.options.onBaseMap(base);
  }

  private put(id: SourceId, features: Feature[]) {
    this.content[id] = features;
    void this.map
      .getSource<GeoJSONSource>(id)
      ?.setData({ type: 'FeatureCollection', features })
      .catch(() => undefined);
  }

  private addContent() {
    const { map } = this;
    const images = {
      pin: () => pinImage(this.theme, false),
      'pin-selected': () => pinImage(this.theme, true),
      me: positionImage,
    };
    for (const [name, image] of Object.entries(images)) {
      if (!map.hasImage(name)) map.addImage(name, image(), { pixelRatio: PIXEL_RATIO });
    }
    for (const id of SOURCES) {
      if (map.getSource(id)) continue;
      map.addSource(id, {
        type: 'geojson',
        data: { type: 'FeatureCollection', features: this.content[id] },
        ...(id === 'places' && {
          cluster: true,
          clusterRadius: 26,
          clusterMaxZoom: 14,
          clusterMinPoints: 2,
        }),
      });
    }
    if (map.getLayer('counts')) return;
    const blue = token('--color-blue');
    map.addLayer({
      id: 'accuracy',
      type: 'fill',
      source: 'accuracy',
      paint: { 'fill-color': blue, 'fill-opacity': 0.15 },
    });
    map.addLayer({
      id: 'accuracy-edge',
      type: 'line',
      source: 'accuracy',
      paint: { 'line-color': blue, 'line-width': 2 },
    });
    const symbols = (
      id: (typeof LAYERS)[number] | 'me',
      source: SourceId,
      layout: SymbolLayerSpecification['layout'],
      filter?: SymbolLayerSpecification['filter'],
    ) =>
      map.addLayer({
        id,
        type: 'symbol',
        source,
        ...(filter && { filter }),
        layout: { 'icon-allow-overlap': true, 'icon-ignore-placement': true, ...layout },
      });
    const bubble = (count: string): SymbolLayerSpecification['layout'] => ({
      'icon-image': ['concat', 'bubble:', ['to-string', ['get', count]]],
    });
    symbols('counts', 'counts', bubble('count'));
    symbols('clusters', 'places', bubble('point_count'), ['has', 'point_count']);
    symbols('places', 'places', { 'icon-image': 'pin', 'icon-anchor': 'bottom' }, [
      '!',
      ['has', 'point_count'],
    ]);
    // Not a circle layer: the buildings of the base map would cover it.
    symbols('me', 'me', { 'icon-image': 'me' });
    symbols('selected', 'selected', { 'icon-image': 'pin-selected', 'icon-anchor': 'bottom' });
  }

  private featuresAt([x, y]: [number, number], margin: number): MapGeoJSONFeature[] {
    const layers = LAYERS.filter((id) => this.map.getLayer(id));
    if (layers.length === 0) return [];
    const box: [PointLike, PointLike] = [
      [x - margin, y - margin],
      [x + margin, y + margin],
    ];
    return this.map.queryRenderedFeatures(box, { layers });
  }

  private async tap(at: [number, number], margin: number, byKeyboard: boolean) {
    const { map } = this;
    this.touched = true;
    const pins: Hit[] = [];
    let bubble: MapGeoJSONFeature | null = null;
    let bubbleDistance = Infinity;
    for (const feature of this.featuresAt(at, margin)) {
      const coordinates = positionOf(feature);
      const { x, y } = map.project(coordinates);
      const id: unknown = feature.properties.id;
      if (typeof id === 'number') {
        const distance = Math.hypot(x - at[0], y - PIN.height / 2 - at[1]);
        // The tile rounds the position, equally for places that share one.
        pins.push({ id, distance, coordinates });
        continue;
      }
      const distance = Math.hypot(x - at[0], y - at[1]);
      if (distance < bubbleDistance) [bubble, bubbleDistance] = [feature, distance];
    }
    const nearestPin = Math.min(...pins.map(({ distance }) => distance));
    if (bubble && bubbleDistance < nearestPin) {
      await this.openBubble(bubble);
      return;
    }
    const id = pickPlace(pins, this.selectedId);
    this.options.onSelect(id, byKeyboard);
    const hit = pins.find((pin) => pin.id === id);
    if (hit) this.keepClearOfCard(hit.coordinates as [number, number]);
  }

  private keepClearOfCard(coordinates: [number, number]) {
    const limit = this.map.getContainer().clientHeight - CARD_HEIGHT;
    const below = this.map.project(coordinates).y - limit;
    if (below > 0 && limit > CARD_HEIGHT) this.map.panBy([0, below]);
  }

  private async openBubble(feature: MapGeoJSONFeature) {
    const { map } = this;
    const { cluster_id: cluster, bbox } = feature.properties as {
      cluster_id?: number;
      bbox?: string;
    };
    let needed = 0;
    if (bbox) {
      needed = map.cameraForBounds(JSON.parse(bbox) as Bbox, { padding: 40 })?.zoom ?? 0;
    } else if (cluster !== undefined) {
      const source = map.getSource<GeoJSONSource>('places');
      // It fails when the data changed after the tap.
      needed = (await source?.getClusterExpansionZoom(cluster).catch(() => 0)) ?? 0;
      if (this.removed) return;
    }
    // A single place has no extent, which would lead to the closest zoom.
    const max = bbox ? 16 : MAX_ZOOM;
    map.easeTo({
      center: positionOf(feature),
      zoom: bubbleZoom(map.getZoom(), needed, max),
    });
  }
}

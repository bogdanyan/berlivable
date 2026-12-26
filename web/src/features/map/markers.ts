import type { StyleImageSource } from 'maplibre-gl';
import type { Theme } from '../../theme/theme';

/** Drawn at twice the size, for sharp displays. */
export const PIXEL_RATIO = 2;
/** Size of a pin; its tip marks the place. */
export const PIN = { width: 30, height: 38 };
const SELECTED_SCALE = 1.4;
const BUBBLE_PREFIX = 'bubble:';

/** The canvas cannot use CSS variables, so the tokens are read when the images are drawn. */
export const token = (name: string) =>
  getComputedStyle(document.documentElement).getPropertyValue(name).trim();

/** Shared by the server counts and the clusters. */
export const bubbleRadius = (count: number): number =>
  count < 10 ? 15 : count < 50 ? 18 : count < 200 ? 22 : 27;

function draw(
  width: number,
  height: number,
  paint: (context: CanvasRenderingContext2D) => void,
): StyleImageSource {
  const canvas = document.createElement('canvas');
  canvas.width = Math.ceil(width * PIXEL_RATIO);
  canvas.height = Math.ceil(height * PIXEL_RATIO);
  const context = canvas.getContext('2d');
  if (!context) throw new Error('No 2D canvas');
  context.scale(PIXEL_RATIO, PIXEL_RATIO);
  paint(context);
  return context.getImageData(0, 0, canvas.width, canvas.height);
}

/** `count` comes from the image name `bubble:<count>`. Drawn here, so no font server is needed. */
export function bubbleImage(name: string): StyleImageSource | null {
  if (!name.startsWith(BUBBLE_PREFIX)) return null;
  const count = Number(name.slice(BUBBLE_PREFIX.length));
  const radius = bubbleRadius(count);
  const middle = radius + 1;
  return draw(middle * 2, middle * 2, (context) => {
    context.beginPath();
    context.arc(middle, middle, radius - 0.75, 0, 2 * Math.PI);
    context.fillStyle = token('--color-accent');
    context.fill();
    context.lineWidth = 1.5;
    context.strokeStyle = token('--color-text-accent');
    context.stroke();
    context.fillStyle = token('--color-on-accent');
    context.font = `600 ${count < 50 ? 13 : 14}px Inter, system-ui, sans-serif`;
    context.textAlign = 'center';
    context.textBaseline = 'middle';
    context.fillText(
      new Intl.NumberFormat(document.documentElement.lang).format(count),
      middle,
      middle + 0.5,
    );
  });
}

/** One colour for every pin. The selected one is larger and brighter. */
export function pinImage(theme: Theme, selected: boolean): StyleImageSource {
  const scale = selected ? SELECTED_SCALE : 1;
  return draw(PIN.width * scale, PIN.height * scale, (context) => {
    context.scale(scale, scale);
    const shape = new Path2D('M15 36.5S3 24.6 3 14.5a12 12 0 0 1 24 0C27 24.6 15 36.5 15 36.5z');
    context.fillStyle = token(selected ? '--color-accent' : '--color-text-accent');
    context.fill(shape);
    if (selected && theme === 'dark') {
      context.fillStyle = 'rgb(255 255 255 / 45%)';
      context.fill(shape);
    }
    context.lineWidth = 2;
    context.lineJoin = 'round';
    context.strokeStyle = token(selected ? '--color-text' : '--color-surface');
    context.stroke(shape);
    context.beginPath();
    context.arc(15, 14.5, 4.5, 0, 2 * Math.PI);
    context.fillStyle = selected ? token('--color-on-accent') : token('--color-surface');
    context.fill();
  });
}

/** The dot at the person's own position. */
export const positionImage = (): StyleImageSource =>
  draw(24, 24, (context) => {
    context.beginPath();
    context.arc(12, 12, 9, 0, 2 * Math.PI);
    context.fillStyle = token('--color-blue');
    context.fill();
    context.lineWidth = 3;
    context.strokeStyle = '#ffffff';
    context.stroke();
    context.beginPath();
    context.arc(12, 12, 11, 0, 2 * Math.PI);
    context.lineWidth = 1;
    context.strokeStyle = '#0f172a';
    context.stroke();
  });

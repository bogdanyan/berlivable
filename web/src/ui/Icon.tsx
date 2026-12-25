import type { ReactNode } from 'react';

const PIN = 'M12 21.5s-7-6.3-7-12a7 7 0 0 1 14 0c0 5.7-7 12-7 12z';
const GEAR =
  'M10.2 5.1L10.3 2.3L13.7 2.3L13.8 5.1L15.6 5.9L17.7 4L20 6.3L18.1 8.4L18.9 10.2L21.7 10.3L21.7 13.7L18.9 13.8L18.1 15.6L20 17.7L17.7 20L15.6 18.1L13.8 18.9L13.7 21.7L10.3 21.7L10.2 18.9L8.4 18.1L6.3 20L4 17.7L5.9 15.6L5.1 13.8L2.3 13.7L2.3 10.3L5.1 10.2L5.9 8.4L4 6.3L6.3 4L8.4 5.9z';
const THUMB =
  'M7.5 10.5 11.5 3c1.6 0 2.6 1.2 2.3 2.8L13 9.5h5.3a2 2 0 0 1 2 2.4L19 18.4a2 2 0 0 1-2 1.6H7.5zM7.5 10.5h-4V20h4';
const SLASH = 'M3 3l18 18';
const solid = { fill: 'currentColor', stroke: 'none' } as const;

/** Drawn on a 24 px grid with a 2 px line, like the tag icons in `icons/`. */
const ICONS = {
  accessible: (
    <>
      <circle cx="10.5" cy="4" r="2" {...solid} />
      <path d="M10.5 8.5V14h5l2.5 5M10.5 10.5H15M7.8 11.7a5 5 0 1 0 6.8 6.3" />
    </>
  ),
  addPlace: <path d={`${PIN}M12 6.5v6M9 9.5h6`} />,
  award: (
    <>
      <circle cx="12" cy="9" r="6" />
      <path d="m8.5 14-1.5 7.5 5-2.5 5 2.5-1.5-7.5" />
    </>
  ),
  calendar: (
    <>
      <rect x="3.5" y="5" width="17" height="15.5" rx="2" />
      <path d="M3.5 10h17M8 3v4M16 3v4" />
    </>
  ),
  check: <path d="M5 12.5 9.5 17 19 7.5" />,
  chevronDown: <path d="m6 9 6 6 6-6" />,
  chevronLeft: <path d="m15 5-7 7 7 7" />,
  chevronRight: <path d="m9 5 7 7-7 7" />,
  clock: (
    <>
      <circle cx="12" cy="12" r="9" />
      <path d="M12 7v5l3.5 2" />
    </>
  ),
  close: <path d="M6 6l12 12M18 6 6 18" />,
  cloudOff: (
    <path
      d={`M8.5 7.7A5.5 5.5 0 0 1 17.4 10a4.3 4.3 0 0 1 3 7M6 9.8A4.6 4.6 0 0 0 7 19h11.5${SLASH}`}
    />
  ),
  database: (
    <path d="M4.5 5.5c0-1.7 3.4-3 7.5-3s7.5 1.3 7.5 3-3.4 3-7.5 3-7.5-1.3-7.5-3v13c0 1.7 3.4 3 7.5 3s7.5-1.3 7.5-3v-13M4.5 12c0 1.7 3.4 3 7.5 3s7.5-1.3 7.5-3" />
  ),
  edit: <path d="M4 20l1-4.5L16.5 4 20 7.5 8.5 19zM14 6.5l3.5 3.5" />,
  external: <path d="M14 4h6v6M20 4l-9 9M18 13.5V20H4V6h6.5" />,
  filters: (
    <>
      <path d="M3 7h9.5M17.5 7H21M3 17h3.5M11.5 17H21" />
      <circle cx="15" cy="7" r="2.5" />
      <circle cx="9" cy="17" r="2.5" />
    </>
  ),
  globe: (
    <>
      <circle cx="12" cy="12" r="9" />
      <ellipse cx="12" cy="12" rx="4" ry="9" />
      <path d="M3 12h18" />
    </>
  ),
  home: <path d="M2.5 12 12 3.5l9.5 8.5M5 10v10h4.5v-6h5v6H19V10" />,
  homeFilled: <path d="M12 2.8 2 12h3v8.5h4.8v-6h4.4v6H19V12h3z" {...solid} />,
  image: (
    <>
      <rect x="3" y="4.5" width="18" height="15" rx="2" />
      <circle cx="8.5" cy="9.5" r="1.5" />
      <path d="m4 17.5 5-4.5 3.5 3 3-2.5 5 4" />
    </>
  ),
  inbox: <path d="M4 5h16v14H4zM4 14h4.5a3.5 3.5 0 0 0 7 0H20" />,
  info: (
    <>
      <circle cx="12" cy="12" r="9" />
      <path d="M12 11v5.5M12 7.6h.01" />
    </>
  ),
  locate: (
    <>
      <circle cx="12" cy="12" r="6.5" />
      <circle cx="12" cy="12" r="2.5" {...solid} />
      <path d="M12 2.5v3M12 18.5v3M2.5 12h3M18.5 12h3" />
    </>
  ),
  lock: (
    <>
      <rect x="5" y="10.5" width="14" height="10" rx="2" />
      <path d="M8 10.5v-3a4 4 0 0 1 8 0v3" />
    </>
  ),
  map: <path d="M9 4 3.5 6v14L9 18l6 2 5.5-2V4L15 6zM9 4v14M15 6v14" />,
  mapFilled: (
    <path
      d="M2.8 6.1 8.1 4v14.2l-5.3 2.1zM9.7 4l4.6 1.6v14.3l-4.6-1.6zM15.9 5.8l5.3-2.1v14.2L15.9 20z"
      {...solid}
    />
  ),
  minus: <path d="M7.5 12h9" strokeWidth="3.8" />,
  money: (
    <>
      <rect x="2.5" y="6" width="19" height="12" rx="2" />
      <circle cx="12" cy="12" r="2.5" />
      <path d="M6 12h.01M18 12h.01" />
    </>
  ),
  moon: <path d="M20 14.5A8.5 8.5 0 1 1 9.5 4 6.8 6.8 0 0 0 20 14.5z" />,
  navigation: <path d="M20.5 3.5 3.5 10.6l7 2.9 2.9 7z" />,
  paw: (
    <g {...solid}>
      <ellipse cx="4.8" cy="11" rx="2" ry="2.5" />
      <ellipse cx="9.2" cy="6" rx="2" ry="2.6" />
      <ellipse cx="14.8" cy="6" rx="2" ry="2.6" />
      <ellipse cx="19.2" cy="11" rx="2" ry="2.5" />
      <path d="M12 11c2.7 0 5.5 3.2 5.5 5.9 0 1.8-1.3 2.8-2.8 2.8-1 0-1.8-.4-2.7-.4s-1.7.4-2.7.4c-1.5 0-2.8-1-2.8-2.8C6.5 14.2 9.3 11 12 11z" />
    </g>
  ),
  pin: (
    <>
      <path d={PIN} />
      <circle cx="12" cy="9.5" r="2.5" />
    </>
  ),
  pinOff: <path d={`${PIN}${SLASH}`} />,
  plus: <path d="M12 7.5v9M7.5 12h9" strokeWidth="3.8" />,
  refresh: <path d="M19.5 12a7.5 7.5 0 1 1-2.2-5.3L19.5 9M19.5 4v5h-5" />,
  searchOff: (
    <>
      <circle cx="10.5" cy="10.5" r="7" />
      <path d="m15.5 15.5 5.5 5.5M8.5 8.5l4 4m0-4-4 4" />
    </>
  ),
  settings: (
    <>
      <path d={GEAR} />
      <circle cx="12" cy="12" r="3" />
    </>
  ),
  settingsFilled: (
    <path
      d={`${GEAR}M12 8.5a3.5 3.5 0 1 0 0 7 3.5 3.5 0 0 0 0-7z`}
      fill="currentColor"
      fillRule="evenodd"
      strokeWidth="1"
    />
  ),
  shieldCheck: (
    <path d="M12 3 5 5.8v5.4c0 4.5 2.9 7.8 7 9.8 4.1-2 7-5.3 7-9.8V5.8zM8.8 12l2.3 2.3 4.2-4.4" />
  ),
  sort: <path d="M8 4v15M4.5 15.5 8 19l3.5-3.5M16 20V5M12.5 8.5 16 5l3.5 3.5" />,
  suggest: (
    <>
      <circle cx="12" cy="12" r="9" />
      <path d="M12 8v8M8 12h8" />
    </>
  ),
  suggestFilled: (
    <path
      d="M12 2a10 10 0 1 0 0 20 10 10 0 0 0 0-20zM11 7h2v4h4v2h-4v4h-2v-4H7v-2h4z"
      {...solid}
      fillRule="evenodd"
    />
  ),
  sun: (
    <>
      <circle cx="12" cy="12" r="4" />
      <path d="M12 2.5v2M12 19.5v2M2.5 12h2M19.5 12h2M5.3 5.3l1.4 1.4M17.3 17.3l1.4 1.4M5.3 18.7l1.4-1.4M17.3 6.7l1.4-1.4" />
    </>
  ),
  system: (
    <>
      <rect x="3" y="4.5" width="18" height="12" rx="2" />
      <path d="M8.5 20.5h7M12 16.5v4" />
    </>
  ),
  thumbDown: <path d={THUMB} transform="rotate(180 12 12)" />,
  thumbUp: <path d={THUMB} />,
  trash: <path d="M4 6.5h16M9 6.5V4h6v2.5M6 6.5l1 14h10l1-14M10 10.5v6M14 10.5v6" />,
  user: (
    <>
      <circle cx="12" cy="8" r="4" />
      <path d="M4.5 20.5c.8-4 3.8-6 7.5-6s6.7 2 7.5 6" />
    </>
  ),
} satisfies Record<string, ReactNode>;

export type IconName = keyof typeof ICONS;
export const ICON_NAMES = Object.keys(ICONS) as IconName[];

/** Decorative: the control or text around it carries the name. */
export function Icon({ name, size = 20 }: { name: IconName; size?: number }) {
  return (
    <svg
      viewBox="0 0 24 24"
      width={size}
      height={size}
      fill="none"
      stroke="currentColor"
      strokeWidth="2"
      strokeLinecap="round"
      strokeLinejoin="round"
      style={{ flex: 'none' }}
      aria-hidden="true"
    >
      {ICONS[name]}
    </svg>
  );
}

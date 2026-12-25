import { lazy, Suspense } from 'react';
import type { RouteObject } from 'react-router';
import { FiltersPage } from '../features/filters/FiltersPage';
import { HomePage } from '../features/home/HomePage';
import { MapPage } from '../features/map/MapPage';
import { PlacePage } from '../features/place/PlacePage';
import { SettingsPage } from '../features/settings/SettingsPage';
import { SuggestPage } from '../features/suggest/SuggestPage';
import { LoadingState } from '../ui/StateViews';
import { AppShell, type RouteHandle } from './AppShell';
import { NotFoundPage } from './NotFoundPage';

const GalleryPage = lazy(() => import('./gallery/GalleryPage'));
const detail: RouteHandle = { detail: true };

export const routes: RouteObject[] = [
  {
    element: <AppShell />,
    children: [
      { path: '/', element: <HomePage /> },
      { path: '/filters', element: <FiltersPage />, handle: detail },
      { path: '/map', element: <MapPage /> },
      { path: '/places/:id', element: <PlacePage />, handle: detail },
      { path: '/suggest', element: <SuggestPage /> },
      { path: '/settings', element: <SettingsPage /> },
      {
        path: '/gallery',
        element: (
          <Suspense fallback={<LoadingState />}>
            <GalleryPage />
          </Suspense>
        ),
        handle: detail,
      },
      { path: '*', element: <NotFoundPage /> },
    ],
  },
];

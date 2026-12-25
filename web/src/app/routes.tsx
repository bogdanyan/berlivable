import { lazy, Suspense } from 'react';
import type { RouteObject } from 'react-router';
import { FiltersPage } from '../features/filters/FiltersPage';
import { HomePage } from '../features/home/HomePage';
import { MapPage } from '../features/map/MapPage';
import { OnboardingGate } from '../features/onboarding/OnboardingGate';
import { PlacePage } from '../features/place/PlacePage';
import { AccessibilityPage } from '../features/settings/AccessibilityPage';
import { DataSourcesPage } from '../features/settings/DataSourcesPage';
import { LegalPage } from '../features/settings/LegalPage';
import { SettingsPage } from '../features/settings/SettingsPage';
import { SuggestPage } from '../features/suggest/SuggestPage';
import { LoadingState } from '../ui/StateViews';
import { AppShell, type RouteHandle } from './AppShell';
import { ErrorPage } from './ErrorPage';
import { NotFoundPage } from './NotFoundPage';

const GalleryPage = lazy(() => import('./gallery/GalleryPage'));
const detail: RouteHandle = { detail: true };

export const routes: RouteObject[] = [
  {
    element: (
      <OnboardingGate>
        <AppShell />
      </OnboardingGate>
    ),
    errorElement: <ErrorPage />,
    children: [
      {
        // Inside the shell, so that the navigation survives a page that fails to render.
        errorElement: <ErrorPage />,
        children: [
          { path: '/', element: <HomePage /> },
          { path: '/filters', element: <FiltersPage />, handle: detail },
          { path: '/map', element: <MapPage /> },
          { path: '/places/:id', element: <PlacePage />, handle: detail },
          { path: '/suggest', element: <SuggestPage /> },
          { path: '/settings', element: <SettingsPage /> },
          { path: '/data-sources', element: <DataSourcesPage />, handle: detail },
          { path: '/accessibility', element: <AccessibilityPage />, handle: detail },
          { path: '/legal', element: <LegalPage />, handle: detail },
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
    ],
  },
];

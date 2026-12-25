import type { RouteObject } from 'react-router';
import { FiltersPage } from '../features/filters/FiltersPage';
import { HomePage } from '../features/home/HomePage';
import { MapPage } from '../features/map/MapPage';
import { PlacePage } from '../features/place/PlacePage';
import { SettingsPage } from '../features/settings/SettingsPage';
import { SuggestPage } from '../features/suggest/SuggestPage';
import { NotFoundPage } from './NotFoundPage';

export const routes: RouteObject[] = [
  { path: '/', element: <HomePage /> },
  { path: '/filters', element: <FiltersPage /> },
  { path: '/map', element: <MapPage /> },
  { path: '/places/:id', element: <PlacePage /> },
  { path: '/suggest', element: <SuggestPage /> },
  { path: '/settings', element: <SettingsPage /> },
  { path: '*', element: <NotFoundPage /> },
];

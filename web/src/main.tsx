import { StrictMode } from 'react';
import { createRoot } from 'react-dom/client';
import { App } from './app/App';
import { restoreLocation } from './state/location';
import { followSystemTextSize } from './theme/textSize';
import './theme/tokens.css';
import './theme/global.css';

const root = document.getElementById('root');
if (!root) throw new Error('#root is missing from index.html');

followSystemTextSize();
void restoreLocation();

createRoot(root).render(
  <StrictMode>
    <App />
  </StrictMode>,
);

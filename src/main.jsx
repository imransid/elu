/**
 * EluInstnt — React Entry Point
 * ===============================
 * Mounts the React app into the DOM.
 * Imports global styles (Tailwind + custom design system).
 */

import { StrictMode } from 'react';
import { createRoot } from 'react-dom/client';
import App from './App.jsx';
import { applyTheme, getStoredTheme } from './lib/theme.js';
import './styles/globals.css';

// Apply the saved theme before the first render so there's no dark→light flash.
applyTheme(getStoredTheme());

// Only macOS draws content under the title bar (traffic lights + drag strip);
// globals.css removes that top spacer everywhere else.
document.documentElement.dataset.platform = /mac/i.test(navigator.platform || navigator.userAgent)
  ? 'mac'
  : 'other';

createRoot(document.getElementById('root')).render(
  <StrictMode>
    <App />
  </StrictMode>,
);

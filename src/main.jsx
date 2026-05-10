/**
 * EluInstnt — React Entry Point
 * ===============================
 * Mounts the React app into the DOM.
 * Imports global styles (Tailwind + custom design system).
 */

import { StrictMode } from 'react';
import { createRoot } from 'react-dom/client';
import App from './App.jsx';
import './styles/globals.css';

createRoot(document.getElementById('root')).render(
  <StrictMode>
    <App />
  </StrictMode>,
);

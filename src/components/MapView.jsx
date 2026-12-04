/**
 * EluInstnt — MapView Component
 * ================================
 * Interactive Leaflet map for selecting business locations.
 * The basemap follows the app theme (satellite in dark, topographic in
 * light). Click anywhere to drop a pin; the parent is
 * notified immediately (with coordinates) and again when
 * reverse-geocoding resolves. If geocoding fails, the coordinates
 * still work — the UI never gets stuck on "Click on the map to select…".
 *
 * Also exposes an imperative `gotoLocation(lat, lng, {city, country})`
 * handle (via forwarded ref) so parents can programmatically place a pin
 * from a search box.
 */

import { forwardRef, useEffect, useImperativeHandle, useRef, useState } from 'react';
import L from 'leaflet';
import { MousePointerClick } from 'lucide-react';
import { getTheme, useTheme } from '../lib/theme.js';

// Esri basemaps: free, no API key. CARTO's dark_all now serves an
// "API KEY REQUIRED" tile, and tile.openstreetmap.org 403s the packaged
// app (file:// sends no Referer). Dark = satellite imagery (dimmed in CSS)
// with the dark-canvas city labels on top, plus soft roads once zoomed to
// city level (at world zoom they're just clutter); light = topographic,
// which has its own labels and roads. Tile filters live in globals.css
// (.elu-tiles-base).
const ESRI = 'https://server.arcgisonline.com/ArcGIS/rest/services';
const BASEMAPS = {
  dark: {
    base: 'World_Imagery',
    overlays: [
      { service: 'Reference/World_Transportation', minZoom: 8, opacity: 0.6 },
      { service: 'Canvas/World_Dark_Gray_Reference', maxZoom: 16 },
    ],
  },
  light: { base: 'World_Topo_Map', overlays: [] },
};
const tileUrl = (service) => `${ESRI}/${service}/MapServer/tile/{z}/{y}/{x}`;

// Brand teardrop pin with a pulsing ground ring (animations in globals.css).
const PIN_ICON = L.divIcon({
  className: 'elu-pin',
  html: `
    <span class="elu-pin-pulse"></span>
    <svg class="elu-pin-body" viewBox="0 0 32 42" width="32" height="42" aria-hidden="true">
      <defs>
        <linearGradient id="elu-pin-fill" x1="0" y1="0" x2="0" y2="1">
          <stop offset="0" stop-color="#8446ff"/>
          <stop offset="1" stop-color="#5b21b6"/>
        </linearGradient>
      </defs>
      <path d="M16 1C7.7 1 1 7.6 1 15.8 1 26.6 16 41 16 41s15-14.4 15-25.2C31 7.6 24.3 1 16 1z"
            fill="url(#elu-pin-fill)" stroke="#fff" stroke-width="2"/>
      <circle cx="16" cy="15.5" r="5.5" fill="#fff"/>
    </svg>`,
  iconSize: [32, 42],
  iconAnchor: [16, 41],
});

async function reverseGeocode(lat, lng, signal) {
  const url = `https://nominatim.openstreetmap.org/reverse?format=json&lat=${lat}&lon=${lng}&zoom=10&addressdetails=1`;
  const response = await fetch(url, {
    signal,
    headers: { Accept: 'application/json' },
  });
  if (!response.ok) throw new Error(`Geocode HTTP ${response.status}`);
  const data = await response.json();
  const a = data.address || {};
  return {
    city: a.city || a.town || a.village || a.hamlet || a.county || 'Unknown',
    country: a.country || 'Unknown',
    state: a.state || '',
    displayName: data.display_name || '',
  };
}

// Replace the basemap layers on the map with the set for `theme`.
// `basemapRef.current` holds { theme, layers } for the set currently shown.
function setBasemap(map, basemapRef, theme) {
  if (basemapRef.current?.theme === theme) return;
  basemapRef.current?.layers.forEach((layer) => layer.remove());
  const { base, overlays } = BASEMAPS[theme];
  const layers = [
    L.tileLayer(tileUrl(base), { className: 'elu-tiles-base', maxZoom: 19 }),
    ...overlays.map(({ service, ...options }) => L.tileLayer(tileUrl(service), options)),
  ];
  layers.forEach((layer) => layer.addTo(map));
  basemapRef.current = { theme, layers };
}

const MapView = forwardRef(function MapView({ onLocationSelect }, ref) {
  const mapRef = useRef(null);
  const mapInstanceRef = useRef(null);
  const markerRef = useRef(null);
  const onSelectRef = useRef(onLocationSelect);
  const pendingGeocodeRef = useRef(null);
  const basemapRef = useRef(null);
  const [hasPin, setHasPin] = useState(false);
  const { theme } = useTheme();

  // Keep the latest callback accessible to the Leaflet click handler
  // without having to re-attach it on every render.
  useEffect(() => {
    onSelectRef.current = onLocationSelect;
  }, [onLocationSelect]);

  function placePin(lat, lng) {
    const map = mapInstanceRef.current;
    if (!map) return;
    // Re-create (rather than move) the marker so the drop-in animation replays.
    markerRef.current?.remove();
    markerRef.current = L.marker([lat, lng], { icon: PIN_ICON, interactive: false }).addTo(map);
    setHasPin(true);
  }

  async function selectLatLng(lat, lng, prefilled) {
    placePin(lat, lng);

    // Step 1: notify parent immediately with coordinates so the UI updates
    // the instant the user clicks — no waiting on a network round-trip.
    onSelectRef.current?.({
      lat,
      lng,
      city: prefilled?.city || 'Locating…',
      country: prefilled?.country || '',
      state: prefilled?.state || '',
      displayName:
        prefilled?.displayName || `${lat.toFixed(4)}, ${lng.toFixed(4)}`,
      resolving: !prefilled,
    });

    if (prefilled) return;

    // Step 2: try to enrich with a reverse geocode (best-effort, 6s timeout).
    if (pendingGeocodeRef.current) pendingGeocodeRef.current.abort();
    const controller = new AbortController();
    pendingGeocodeRef.current = controller;
    const timeout = setTimeout(() => controller.abort(), 6000);
    try {
      const geo = await reverseGeocode(lat, lng, controller.signal);
      onSelectRef.current?.({ lat, lng, ...geo, resolving: false });
    } catch {
      onSelectRef.current?.({
        lat,
        lng,
        city: `Pin ${lat.toFixed(2)}°, ${lng.toFixed(2)}°`,
        country: 'Unknown',
        state: '',
        displayName: `${lat.toFixed(4)}, ${lng.toFixed(4)}`,
        resolving: false,
      });
    } finally {
      clearTimeout(timeout);
      if (pendingGeocodeRef.current === controller) pendingGeocodeRef.current = null;
    }
  }

  useImperativeHandle(ref, () => ({
    gotoLocation: (lat, lng, meta) => {
      const map = mapInstanceRef.current;
      if (!map) return;
      map.flyTo([lat, lng], Math.max(map.getZoom(), 10), { duration: 1.2 });
      selectLatLng(lat, lng, meta);
    },
  }));

  useEffect(() => {
    if (mapInstanceRef.current) return;

    const map = L.map(mapRef.current, {
      center: [30, 0],
      zoom: 3,
      minZoom: 2,
      maxZoom: 14,
      zoomControl: true,
      attributionControl: false,
      worldCopyJump: true,
    });

    setBasemap(map, basemapRef, getTheme());

    map.on('click', (e) => {
      const { lat, lng } = e.latlng;
      selectLatLng(lat, lng);
    });

    mapInstanceRef.current = map;

    // Leaflet needs a size recomputation once the container reaches its real
    // dimensions (flex children, animations, etc.). Observe the container
    // and keep the map honest.
    const ro = new ResizeObserver(() => {
      try {
        map.invalidateSize();
      } catch {
        /* map removed */
      }
    });
    ro.observe(mapRef.current);
    // Also kick once on next frame in case the observer fires before mount.
    requestAnimationFrame(() => {
      try {
        map.invalidateSize();
      } catch {
        /* ignore */
      }
    });

    return () => {
      ro.disconnect();
      if (pendingGeocodeRef.current) pendingGeocodeRef.current.abort();
      map.remove();
      mapInstanceRef.current = null;
      markerRef.current = null;
      basemapRef.current = null;
    };
  }, []);

  // Swap basemaps when the theme is toggled while the map is open.
  useEffect(() => {
    const map = mapInstanceRef.current;
    if (map) setBasemap(map, basemapRef, theme);
  }, [theme]);

  return (
    <div className="elu-map">
      <div
        ref={mapRef}
        id="map-view"
        style={{ width: '100%', height: '100%', cursor: 'crosshair' }}
      />
      <div className="elu-map-vignette" aria-hidden="true" />
      {!hasPin && (
        <div className="elu-map-hint">
          <MousePointerClick size={14} />
          Click anywhere to drop a pin
        </div>
      )}
    </div>
  );
});

export default MapView;

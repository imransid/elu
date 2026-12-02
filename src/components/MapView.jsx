/**
 * EluInstnt — MapView Component
 * ================================
 * Interactive Leaflet map for selecting business locations.
 * Dark-themed tiles. Click anywhere to drop a pin; the parent is
 * notified immediately (with coordinates) and again when
 * reverse-geocoding resolves. If geocoding fails, the coordinates
 * still work — the UI never gets stuck on "Click on the map to select…".
 *
 * Also exposes an imperative `gotoLocation(lat, lng, {city, country})`
 * handle (via forwarded ref) so parents can programmatically place a pin
 * from a search box.
 */

import { forwardRef, useEffect, useImperativeHandle, useRef } from 'react';
import L from 'leaflet';

const SELECTED_ICON = L.divIcon({
  className: '',
  html: `<div style="
    width: 24px; height: 24px;
    background: #6d28d9;
    border: 3px solid white;
    border-radius: 50%;
    box-shadow: 0 2px 8px rgba(0,0,0,0.4);
  "></div>`,
  iconSize: [24, 24],
  iconAnchor: [12, 12],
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

const MapView = forwardRef(function MapView({ onLocationSelect }, ref) {
  const mapRef = useRef(null);
  const mapInstanceRef = useRef(null);
  const markerRef = useRef(null);
  const onSelectRef = useRef(onLocationSelect);
  const pendingGeocodeRef = useRef(null);

  // Keep the latest callback accessible to the Leaflet click handler
  // without having to re-attach it on every render.
  useEffect(() => {
    onSelectRef.current = onLocationSelect;
  }, [onLocationSelect]);

  function placePin(lat, lng) {
    const map = mapInstanceRef.current;
    if (!map) return;
    if (markerRef.current) {
      markerRef.current.setLatLng([lat, lng]);
    } else {
      markerRef.current = L.marker([lat, lng], { icon: SELECTED_ICON }).addTo(map);
    }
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
      map.setView([lat, lng], Math.max(map.getZoom(), 10), { animate: true });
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

    // Esri dark gray canvas: free, no API key. CARTO's dark_all now serves an
    // "API KEY REQUIRED" tile, and tile.openstreetmap.org 403s the packaged
    // app (file:// sends no Referer). Base = land/water + country names,
    // Reference = city labels on top.
    const esri = 'https://server.arcgisonline.com/ArcGIS/rest/services/Canvas';
    L.tileLayer(`${esri}/World_Dark_Gray_Base/MapServer/tile/{z}/{y}/{x}`, {
      maxZoom: 16,
    }).addTo(map);
    L.tileLayer(`${esri}/World_Dark_Gray_Reference/MapServer/tile/{z}/{y}/{x}`, {
      maxZoom: 16,
    }).addTo(map);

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
    };
  }, []);

  return (
    <div
      ref={mapRef}
      id="map-view"
      style={{ width: '100%', height: '100%', cursor: 'crosshair' }}
    />
  );
});

export default MapView;

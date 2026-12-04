/**
 * EluInstnt — Map Picker Screen
 * ===============================
 * Streamlined "New Pipeline" flow:
 *   - Type a location (city, state, or country). Autocomplete suggestions
 *     appear live as you type, powered by Nominatim.
 *   - Pick a suggestion → the map re-centers on it (visual confirmation).
 *     Clicking the map is fully optional.
 *   - Business type defaults to "Design Agency" but the full dropdown
 *     remains available for other verticals.
 */

import { useCallback, useEffect, useRef, useState } from 'react';
import { useNavigate } from 'react-router-dom';
import { motion } from 'framer-motion';
import {
  ArrowRight,
  Briefcase,
  Loader2,
  MapPin,
  Play,
  Search,
} from 'lucide-react';
import MapView from '../components/MapView.jsx';
import { getPipelineRuns, startPipeline } from '../api/client.js';
import { useRunningPipelines } from '../lib/useRunningPipelines.js';
import { useConfirm } from '../components/ConfirmDialog.jsx';

const sameText = (a, b) => (a || '').trim().toLowerCase() === (b || '').trim().toLowerCase();

const BUSINESS_TYPES = [
  'Design Agency',
  'Dentist', 'Plumber', 'Restaurant', 'Electrician', 'Lawyer',
  'Accountant', 'Real Estate Agent', 'Auto Repair', 'Gym',
  'Hair Salon', 'Chiropractor', 'Veterinarian', 'Photographer',
  'Landscaper', 'Roofing', 'HVAC', 'Cleaning Service', 'Pest Control',
  'Insurance Agent', 'Financial Advisor', 'Marketing Agency',
  'Web Design', 'Florist', 'Bakery', 'Coffee Shop', 'Spa',
];

const DEFAULT_BUSINESS_TYPE = 'design agency';

// Special vertical with a display label that differs from the value we send
// to the backend. The value ("software company") is what gets saved on every
// lead's business_type AND drives both scrapers: it's the Overpass tag-filter
// key in workers/scraper.py and the Google Maps free-text query
// ("software company in <location>"), which surfaces mobile- and web-app
// development houses.
const SOFTWARE_TYPE = {
  label: 'Software / App-Dev Companies',
  value: 'software company',
};

// High-value B2B software niches. Like SOFTWARE_TYPE, the value is the
// free-text Google Maps query ("fintech company in <location>") AND the
// Overpass tag-filter key in workers/scraper.py, and it's saved verbatim on
// each lead's business_type.
const NICHES = [
  { label: 'AI Agents / RAG', value: 'ai company' },
  { label: 'Generative AI', value: 'generative ai company' },
  { label: 'Robotics', value: 'robotics company' },
  { label: 'Defense', value: 'defense company' },
  { label: 'Fintech / Payments', value: 'fintech company' },
  { label: 'Proptech / Real-Estate Marketplaces', value: 'proptech company' },
  { label: 'Healthtech', value: 'healthtech company' },
];

async function geocodeSearch(query, signal) {
  const url =
    'https://nominatim.openstreetmap.org/search?format=json&limit=6&addressdetails=1&q=' +
    encodeURIComponent(query);
  const res = await fetch(url, { signal, headers: { Accept: 'application/json' } });
  if (!res.ok) throw new Error(`Search HTTP ${res.status}`);
  return res.json();
}

function labelFor(row) {
  const a = row.address || {};
  return (
    a.city || a.town || a.village || a.hamlet ||
    a.state || a.country || row.display_name?.split(',')[0] || 'Unknown'
  );
}

export default function MapPicker() {
  const navigate = useNavigate();
  const confirm = useConfirm();
  const running = useRunningPipelines(5000);
  const mapRef = useRef(null);
  const searchAbortRef = useRef(null);
  const debounceRef = useRef(null);
  const inputRef = useRef(null);

  const [selectedLocation, setSelectedLocation] = useState(null);
  const [businessType, setBusinessType] = useState(DEFAULT_BUSINESS_TYPE);
  const [isStarting, setIsStarting] = useState(false);
  const [error, setError] = useState(null);

  const [searchQuery, setSearchQuery] = useState('');
  const [searchResults, setSearchResults] = useState([]);
  const [searching, setSearching] = useState(false);
  const [showDropdown, setShowDropdown] = useState(false);

  const handleMapClick = useCallback((location) => {
    setSelectedLocation(location);
    if (location?.city && location.city !== 'Locating…') {
      setSearchQuery(location.displayName || location.city);
    }
    setError(null);
  }, []);

  // Debounced live autocomplete as the user types.
  useEffect(() => {
    const q = searchQuery.trim();
    if (debounceRef.current) clearTimeout(debounceRef.current);
    if (searchAbortRef.current) searchAbortRef.current.abort();

    if (q.length < 2) {
      setSearchResults([]);
      setSearching(false);
      return;
    }

    debounceRef.current = setTimeout(async () => {
      const controller = new AbortController();
      searchAbortRef.current = controller;
      setSearching(true);
      setError(null);
      try {
        const rows = await geocodeSearch(q, controller.signal);
        setSearchResults(rows);
        // Only pop the list open while the user is typing — a map click also
        // fills the box, and shouldn't drop suggestions over the map.
        setShowDropdown(document.activeElement === inputRef.current);
      } catch (err) {
        if (err.name !== 'AbortError') {
          setError('Search failed. Check your internet connection.');
        }
      } finally {
        setSearching(false);
      }
    }, 300);

    return () => {
      if (debounceRef.current) clearTimeout(debounceRef.current);
    };
  }, [searchQuery]);

  function pickSearchResult(row) {
    const lat = parseFloat(row.lat);
    const lng = parseFloat(row.lon);
    const a = row.address || {};
    const primary = labelFor(row);
    const meta = {
      lat,
      lng,
      city: primary,
      country: a.country || '',
      state: a.state || '',
      displayName: row.display_name || primary,
    };
    mapRef.current?.gotoLocation(lat, lng, meta);
    setSelectedLocation(meta);
    setSearchResults([]);
    setShowDropdown(false);
    setSearchQuery(row.display_name || primary);
    inputRef.current?.blur();
  }

  async function handleStartPipeline() {
    const typed = searchQuery.trim();
    if (!typed && !selectedLocation) {
      setError('Please type or select a location.');
      return;
    }
    if (!businessType) {
      setError('Please pick a business type.');
      return;
    }
    setIsStarting(true);
    setError(null);
    try {
      // Prefer the full Nominatim displayName when the user picked a
      // suggestion — it disambiguates "Springfield, IL" from "Springfield, MO".
      // If they just typed, pass the raw text and let the backend resolve it.
      const locationStr =
        selectedLocation?.displayName ||
        (selectedLocation?.country
          ? `${selectedLocation.city}, ${selectedLocation.country}`
          : selectedLocation?.city) ||
        typed;

      // Pipelines keep running after you leave their page — don't start an
      // identical one on top (it doubles the scraping and splits the leads).
      const { runs } = await getPipelineRuns();
      const duplicate = (runs || []).find(
        (r) => r.status === 'running' && sameText(r.location, locationStr) && sameText(r.business_type, businessType)
      );
      if (duplicate) {
        setIsStarting(false);
        const openIt = await confirm({
          title: 'This search is already running',
          message:
            `Pipeline #${duplicate.id} is already looking for ${businessType} in ` +
            `${locationStr.split(',')[0]}. Starting it again would repeat the work and split the leads between two lists.`,
          confirmLabel: `Open Pipeline #${duplicate.id}`,
          cancelLabel: 'Stay here',
        });
        if (openIt) navigate(`/pipeline/${duplicate.id}`);
        return;
      }

      const result = await startPipeline(locationStr, businessType);
      navigate(`/pipeline/${result.run_id}`);
    } catch (err) {
      setError(
        err.response?.data?.detail ||
          'Failed to start pipeline. Is the backend running?'
      );
      setIsStarting(false);
    }
  }

  const hasLocation = Boolean(selectedLocation || searchQuery.trim());
  const canStart = hasLocation && Boolean(businessType) && !isStarting;

  return (
    <motion.div
      initial={{ opacity: 0 }}
      animate={{ opacity: 1 }}
      exit={{ opacity: 0 }}
      style={{
        height: '100%',
        display: 'flex',
        flexDirection: 'column',
        padding: '24px',
        gap: '20px',
      }}
    >
      <div>
        <h1 style={{
          fontSize: '22px',
          fontWeight: 700,
          color: 'var(--color-text-primary)',
          letterSpacing: '-0.3px',
          marginBottom: '4px',
        }}>
          New Pipeline
        </h1>
        <p style={{ fontSize: '13px', color: 'var(--color-text-tertiary)' }}>
          Type a city, state, or country — we'll find all matching businesses there.
        </p>
      </div>

      {/* Pipelines keep running in the background — show them so leaving
          the live view never looks like the work stopped. */}
      {running.length > 0 && (
        <div
          className="glass-card"
          style={{
            padding: '12px 16px',
            display: 'flex',
            flexDirection: 'column',
            gap: 8,
            borderColor: 'rgba(6, 182, 212, 0.35)',
            background: 'rgba(6, 182, 212, 0.07)',
          }}
        >
          <div style={{ fontSize: 12, fontWeight: 600, color: 'var(--color-accent-cyan)', textTransform: 'uppercase', letterSpacing: 0.5 }}>
            {running.length === 1 ? 'A pipeline is still running' : `${running.length} pipelines are still running`}
          </div>
          {running.map((r) => (
            <div key={r.id} style={{ display: 'flex', alignItems: 'center', gap: 10 }}>
              <Loader2 size={15} className="animate-spin" color="var(--color-accent-cyan)" />
              <div style={{ flex: 1, minWidth: 0, fontSize: 13, color: 'var(--color-text-secondary)', overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }}>
                <strong style={{ color: 'var(--color-text-primary)' }}>Pipeline #{r.id}</strong>
                {' · '}{r.business_type} in {r.location.split(',')[0]}
                {' · '}{r.leads_scraped} scraped · started {new Date(r.started_at).toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' })}
              </div>
              <button className="btn btn-secondary" style={{ padding: '6px 12px' }} onClick={() => navigate(`/pipeline/${r.id}`)}>
                View progress
                <ArrowRight size={14} />
              </button>
            </div>
          ))}
        </div>
      )}

      {/* Primary location search — now lives above the map, not on top of it. */}
      <div style={{ position: 'relative', zIndex: 600 }}>
        <div
          style={{
            display: 'flex',
            alignItems: 'center',
            gap: 10,
            background: 'var(--color-surface-150)',
            border: '1px solid var(--color-surface-300)',
            borderRadius: 'var(--radius-md)',
            padding: '10px 14px',
            boxShadow: 'var(--shadow-sm)',
          }}
        >
          <Search size={16} color="var(--color-text-tertiary)" />
          <input
            ref={inputRef}
            value={searchQuery}
            onChange={(e) => setSearchQuery(e.target.value)}
            onFocus={() => {
              if (searchResults.length > 0) setShowDropdown(true);
            }}
            onBlur={() => {
              // Delay so click on a suggestion registers before the dropdown hides.
              setTimeout(() => setShowDropdown(false), 150);
            }}
            placeholder="Type a location — e.g. Sylhet, California, Bangladesh"
            style={{
              flex: 1,
              background: 'transparent',
              border: 'none',
              outline: 'none',
              color: 'var(--color-text-primary)',
              fontSize: 15,
              fontFamily: 'var(--font-sans)',
            }}
          />
          {searching && <Loader2 size={16} className="animate-pulse-glow" />}
        </div>

        {showDropdown && searchResults.length > 0 && (
          <div
            style={{
              position: 'absolute',
              top: 'calc(100% + 4px)',
              left: 0,
              right: 0,
              background: 'var(--color-surface-150)',
              border: '1px solid var(--color-surface-300)',
              borderRadius: 'var(--radius-md)',
              boxShadow: 'var(--shadow-lg)',
              backdropFilter: 'blur(8px)',
              maxHeight: 280,
              overflowY: 'auto',
            }}
          >
            {searchResults.map((row) => (
              <button
                key={`${row.place_id}`}
                onMouseDown={(e) => e.preventDefault()}
                onClick={() => pickSearchResult(row)}
                style={{
                  display: 'block',
                  width: '100%',
                  textAlign: 'left',
                  padding: '10px 14px',
                  background: 'transparent',
                  border: 'none',
                  color: 'var(--color-text-primary)',
                  fontSize: 13,
                  cursor: 'pointer',
                  borderBottom: '1px solid var(--color-surface-200)',
                }}
                onMouseEnter={(e) => {
                  e.currentTarget.style.background = 'var(--color-surface-200)';
                }}
                onMouseLeave={(e) => {
                  e.currentTarget.style.background = 'transparent';
                }}
              >
                <div style={{ fontWeight: 600 }}>{labelFor(row)}</div>
                <div
                  style={{
                    fontSize: 11,
                    color: 'var(--color-text-tertiary)',
                    marginTop: 2,
                    whiteSpace: 'nowrap',
                    overflow: 'hidden',
                    textOverflow: 'ellipsis',
                  }}
                >
                  {row.display_name}
                </div>
              </button>
            ))}
          </div>
        )}
      </div>

      <div style={{ display: 'flex', gap: '20px', flex: 1, minHeight: 0 }}>
        <div style={{
          flex: 1,
          position: 'relative',
          borderRadius: 'var(--radius-lg)',
          overflow: 'hidden',
          border: '1px solid var(--color-surface-300)',
          minHeight: '400px',
        }}>
          <MapView ref={mapRef} onLocationSelect={handleMapClick} />
        </div>

        <div style={{
          width: '320px',
          display: 'flex',
          flexDirection: 'column',
          gap: '16px',
        }}>
          <div className="glass-card">
            <div style={{
              display: 'flex',
              alignItems: 'center',
              gap: '8px',
              marginBottom: '12px',
              color: 'var(--color-text-secondary)',
              fontSize: '12px',
              fontWeight: 600,
              textTransform: 'uppercase',
              letterSpacing: '0.5px',
            }}>
              <MapPin size={14} />
              Location
            </div>
            {selectedLocation ? (
              <div>
                <div style={{ display: 'flex', alignItems: 'center', gap: 6 }}>
                  <div style={{
                    fontSize: '16px',
                    fontWeight: 600,
                    color: 'var(--color-text-primary)',
                  }}>
                    {selectedLocation.city}
                  </div>
                  {selectedLocation.resolving && (
                    <Loader2 size={12} className="animate-pulse-glow" />
                  )}
                </div>
                {selectedLocation.country && (
                  <div style={{
                    fontSize: '13px',
                    color: 'var(--color-text-tertiary)',
                    marginTop: '2px',
                  }}>
                    {selectedLocation.country}
                  </div>
                )}
                {typeof selectedLocation.lat === 'number' && (
                  <div style={{
                    fontSize: '11px',
                    color: 'var(--color-text-muted)',
                    marginTop: '4px',
                  }}>
                    {selectedLocation.lat.toFixed(4)}, {selectedLocation.lng.toFixed(4)}
                  </div>
                )}
              </div>
            ) : searchQuery.trim() ? (
              <div style={{ color: 'var(--color-text-tertiary)', fontSize: '13px' }}>
                <em>"{searchQuery.trim()}"</em> — the backend will resolve this
                when you start the pipeline.
              </div>
            ) : (
              <div style={{ color: 'var(--color-text-muted)', fontSize: '13px' }}>
                Type a place name above to get started…
              </div>
            )}
          </div>

          <div className="glass-card">
            <div style={{
              display: 'flex',
              alignItems: 'center',
              gap: '8px',
              marginBottom: '12px',
              color: 'var(--color-text-secondary)',
              fontSize: '12px',
              fontWeight: 600,
              textTransform: 'uppercase',
              letterSpacing: '0.5px',
            }}>
              <Briefcase size={14} />
              Business Type
            </div>
            <select
              className="select"
              value={businessType}
              onChange={(e) => setBusinessType(e.target.value)}
            >
              <optgroup label="Tech niches">
                <option value={SOFTWARE_TYPE.value}>{SOFTWARE_TYPE.label}</option>
                {NICHES.map((n) => (
                  <option key={n.value} value={n.value}>
                    {n.label}
                  </option>
                ))}
              </optgroup>
              <optgroup label="Local businesses">
                {BUSINESS_TYPES.map((type) => (
                  <option key={type} value={type.toLowerCase()}>
                    {type}
                  </option>
                ))}
              </optgroup>
            </select>
          </div>

          {error && (
            <motion.div
              initial={{ opacity: 0, y: -5 }}
              animate={{ opacity: 1, y: 0 }}
              style={{
                padding: '10px 14px',
                borderRadius: 'var(--radius-md)',
                background: 'rgba(239, 68, 68, 0.1)',
                border: '1px solid rgba(239, 68, 68, 0.2)',
                color: 'var(--color-accent-red)',
                fontSize: '12px',
              }}
            >
              {error}
            </motion.div>
          )}

          <motion.button
            className="btn btn-primary"
            onClick={handleStartPipeline}
            disabled={!canStart}
            whileHover={canStart ? { scale: 1.02 } : {}}
            whileTap={canStart ? { scale: 0.98 } : {}}
            style={{
              width: '100%',
              padding: '12px',
              fontSize: '14px',
              fontWeight: 600,
              justifyContent: 'center',
              opacity: canStart ? 1 : 0.5,
              cursor: canStart ? 'pointer' : 'not-allowed',
            }}
          >
            {isStarting ? (
              <Loader2 size={16} className="animate-pulse-glow" />
            ) : (
              <Play size={16} />
            )}
            {isStarting ? 'Starting Pipeline…' : 'Start Pipeline'}
          </motion.button>

          <div style={{
            padding: '12px',
            borderRadius: 'var(--radius-md)',
            background: 'var(--color-surface-150)',
            border: '1px solid var(--color-surface-300)',
            fontSize: '11px',
            color: 'var(--color-text-muted)',
            lineHeight: '1.6',
          }}>
            <strong style={{ color: 'var(--color-text-tertiary)' }}>Tips:</strong>
            <ul style={{ margin: '6px 0 0 12px', padding: 0 }}>
              <li>
                Just type a location — we'll find all design agencies there
                automatically.
              </li>
              <li>
                Change the business type if you're targeting something else.
              </li>
              <li>
                The map is optional — it's only there for visual confirmation.
              </li>
              <li>
                Scraping takes a few minutes: each Google Maps result is
                opened to collect its website and phone.
              </li>
              <li>~0.2–0.6 sec delay between scrapes (configurable in Settings).</li>
              <li>
                Leads with <strong>no way to contact them</strong> (no email,
                phone, WhatsApp or real website) are auto-removed after
                scraping — you'll see the count in the live "Pruned" stat.
              </li>
            </ul>
          </div>
        </div>
      </div>
    </motion.div>
  );
}

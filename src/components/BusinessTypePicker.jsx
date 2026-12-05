/**
 * EluInstnt — Business type picker
 * =================================
 * Searchable, grouped dropdown for the New Pipeline business type.
 * groups: [{ label, options: [{ value, label, keywords? }] }].
 *
 * Typing filters by label and keywords ("visa" finds Immigration
 * Consultant) and ranks the best match first. When nothing in the list
 * fits, the typed text can be used as a custom type — the scrapers accept
 * free text. Keyboard: ↑/↓ move, Enter picks, Esc closes; typing while the
 * closed button has focus opens it with that text.
 *
 * The panel is portalled to <body> with fixed positioning so nothing on the
 * page (e.g. New Pipeline's location search, z-index 600) can paint over it.
 */

import { useEffect, useId, useMemo, useRef, useState } from 'react';
import { createPortal } from 'react-dom';
import { Check, Plus, Search } from 'lucide-react';

const norm = (s) =>
  (s || '').toLowerCase().normalize('NFKD').replace(/[̀-ͯ]/g, '').trim();

const words = (s) => norm(s).split(/[^a-z0-9]+/).filter(Boolean);

// How well one query token fits an option: 0 = not at all.
function tokenScore(option, token) {
  const label = norm(option.label);
  if (label.startsWith(token)) return 4;
  if (words(option.label).some((w) => w.startsWith(token))) return 3;
  if (label.includes(token)) return 2;
  if ((option.keywords || []).some((k) => words(k).some((w) => w.startsWith(token)))) return 1;
  return 0;
}

// Every token must fit somewhere; the sum ranks the results.
function score(option, query) {
  let total = 0;
  for (const token of query.split(/\s+/)) {
    const s = tokenScore(option, token);
    if (!s) return 0;
    total += s;
  }
  return total;
}

function Highlight({ text, query }) {
  const q = norm(query);
  const i = q ? norm(text).indexOf(q) : -1;
  if (i < 0) return text;
  return (
    <>
      {text.slice(0, i)}
      <strong style={{ color: 'var(--color-brand-300)', fontWeight: 700 }}>
        {text.slice(i, i + q.length)}
      </strong>
      {text.slice(i + q.length)}
    </>
  );
}

const PANEL_MAX = 380;

// Where the panel goes, from the button's on-screen rect. `up` is decided
// once on open and kept while scrolling so the panel doesn't flip sides.
function measure(button, up) {
  const rect = button?.getBoundingClientRect();
  if (!rect) return null;
  const below = window.innerHeight - rect.bottom - 16;
  const above = rect.top - 16;
  const goUp = up ?? (below < 300 && above > below);
  return {
    up: goUp,
    left: rect.left,
    width: rect.width,
    top: rect.bottom + 6,
    bottom: window.innerHeight - rect.top + 6,
    max: Math.max(180, Math.min(PANEL_MAX, goUp ? above : below)),
  };
}

export default function BusinessTypePicker({ groups, value, onChange }) {
  const [open, setOpen] = useState(false);
  const [query, setQuery] = useState('');
  const [active, setActive] = useState(0);
  const [placement, setPlacement] = useState(null);
  const rootRef = useRef(null);
  const panelRef = useRef(null);
  const buttonRef = useRef(null);
  const inputRef = useRef(null);
  const listRef = useRef(null);
  const listId = useId();

  const allOptions = useMemo(
    () => groups.flatMap((g) => g.options.map((o) => ({ ...o, group: g.label }))),
    [groups]
  );
  const selected = allOptions.find((o) => o.value === value);

  // Browsing: the grouped list. Searching: one list, best match first, with
  // a "use as custom type" row when the text isn't an existing option.
  const { sections, flat } = useMemo(() => {
    const q = norm(query);
    if (!q) {
      const sections = groups.map((g) => ({
        label: g.label,
        options: allOptions.filter((o) => o.group === g.label),
      }));
      return { sections, flat: allOptions };
    }
    const matches = allOptions
      .map((o) => [o, score(o, q)])
      .filter(([, s]) => s > 0)
      .sort((a, b) => b[1] - a[1])
      .map(([o]) => o);
    const exact = allOptions.some((o) => norm(o.label) === q || norm(o.value) === q);
    const flat = exact
      ? matches
      : [...matches, { value: query.trim().toLowerCase(), label: query.trim(), custom: true }];
    return { sections: [{ label: null, options: flat }], flat };
  }, [allOptions, groups, query]);

  function openPanel(initialQuery = '') {
    setPlacement(measure(buttonRef.current));
    setQuery(initialQuery);
    const i = initialQuery ? 0 : allOptions.findIndex((o) => o.value === value);
    setActive(Math.max(0, i));
    setOpen(true);
  }

  function close({ refocus = true } = {}) {
    setOpen(false);
    setQuery('');
    if (refocus) buttonRef.current?.focus();
  }

  function pick(option) {
    if (!option) return;
    onChange(option.value);
    close();
  }

  useEffect(() => {
    if (open) inputRef.current?.focus();
  }, [open]);

  // Close when clicking anywhere outside the picker (button or panel).
  useEffect(() => {
    if (!open) return undefined;
    const onDown = (e) => {
      if (!rootRef.current?.contains(e.target) && !panelRef.current?.contains(e.target)) {
        close({ refocus: false });
      }
    };
    document.addEventListener('mousedown', onDown);
    return () => document.removeEventListener('mousedown', onDown);
  }, [open]);

  // Keep the fixed panel attached to the button when the page scrolls or
  // the window resizes (scrolling inside the list itself is ignored).
  useEffect(() => {
    if (!open) return undefined;
    const follow = (e) => {
      if (e?.target instanceof Node && panelRef.current?.contains(e.target)) return;
      setPlacement((p) => measure(buttonRef.current, p?.up) ?? p);
    };
    window.addEventListener('resize', follow);
    window.addEventListener('scroll', follow, true);
    return () => {
      window.removeEventListener('resize', follow);
      window.removeEventListener('scroll', follow, true);
    };
  }, [open]);

  useEffect(() => {
    listRef.current
      ?.querySelector(`[data-index="${active}"]`)
      ?.scrollIntoView({ block: 'nearest' });
  }, [active, open]);

  function onInputKey(e) {
    if (e.key === 'ArrowDown') {
      e.preventDefault();
      setActive((i) => Math.min(i + 1, flat.length - 1));
    } else if (e.key === 'ArrowUp') {
      e.preventDefault();
      setActive((i) => Math.max(i - 1, 0));
    } else if (e.key === 'Home' && !query) {
      e.preventDefault();
      setActive(0);
    } else if (e.key === 'End' && !query) {
      e.preventDefault();
      setActive(flat.length - 1);
    } else if (e.key === 'Enter') {
      e.preventDefault();
      pick(flat[active]);
    } else if (e.key === 'Escape') {
      e.preventDefault();
      close();
    } else if (e.key === 'Tab') {
      // The input lives at the end of <body>; hand focus back to the button
      // so the browser's Tab continues from the picker's place on the page.
      close();
    }
  }

  function onButtonKey(e) {
    if (e.key === 'ArrowDown' || e.key === 'ArrowUp') {
      e.preventDefault();
      openPanel();
    } else if (e.key.length === 1 && e.key !== ' ' && !e.ctrlKey && !e.metaKey && !e.altKey) {
      e.preventDefault();
      openPanel(e.key);
    }
  }

  let index = -1;
  const activeId = flat[active] ? `${listId}-opt-${active}` : undefined;

  return (
    <div ref={rootRef} style={{ position: 'relative' }}>
      <button
        ref={buttonRef}
        type="button"
        className="select"
        aria-haspopup="listbox"
        aria-expanded={open}
        onClick={() => (open ? close() : openPanel())}
        onKeyDown={onButtonKey}
        style={{
          textAlign: 'left',
          whiteSpace: 'nowrap',
          overflow: 'hidden',
          textOverflow: 'ellipsis',
          borderColor: open ? 'var(--color-brand-500)' : undefined,
        }}
      >
        {selected ? selected.label : value}
        {!selected && value && (
          <span style={{ color: 'var(--color-text-muted)', marginLeft: 6 }}>(custom)</span>
        )}
      </button>

      {open && placement && createPortal(
        <div
          ref={panelRef}
          style={{
            position: 'fixed',
            left: placement.left,
            width: placement.width,
            ...(placement.up ? { bottom: placement.bottom } : { top: placement.top }),
            zIndex: 950, // above page content, below modals (1000+)
            display: 'flex',
            flexDirection: placement.up ? 'column-reverse' : 'column',
            maxHeight: placement.max,
            background: 'var(--color-surface-150)',
            border: '1px solid var(--color-surface-300)',
            borderRadius: 'var(--radius-md)',
            boxShadow: 'var(--shadow-lg)',
            overflow: 'hidden',
          }}
        >
          <div
            style={{
              display: 'flex',
              alignItems: 'center',
              gap: 8,
              padding: '8px 10px',
              borderBottom: placement.up ? 'none' : '1px solid var(--color-surface-300)',
              borderTop: placement.up ? '1px solid var(--color-surface-300)' : 'none',
              flexShrink: 0,
            }}
          >
            <Search size={14} color="var(--color-text-tertiary)" />
            <input
              ref={inputRef}
              role="combobox"
              aria-expanded="true"
              aria-controls={listId}
              aria-activedescendant={activeId}
              aria-autocomplete="list"
              aria-label="Search business types"
              value={query}
              onChange={(e) => {
                setQuery(e.target.value);
                setActive(0);
              }}
              onKeyDown={onInputKey}
              placeholder="Search types — e.g. hospital, visa, travel"
              style={{
                flex: 1,
                minWidth: 0,
                background: 'transparent',
                border: 'none',
                outline: 'none',
                color: 'var(--color-text-primary)',
                fontSize: 13,
                fontFamily: 'var(--font-sans)',
              }}
            />
          </div>

          <div
            ref={listRef}
            id={listId}
            role="listbox"
            aria-label="Business types"
            style={{ overflowY: 'auto', padding: 4, minHeight: 0 }}
          >
            {sections.map((section) => (
              <div key={section.label || 'results'} role="group" aria-label={section.label || 'Results'}>
                {section.label && (
                  <div
                    style={{
                      padding: '8px 10px 4px',
                      fontSize: 11,
                      fontWeight: 600,
                      textTransform: 'uppercase',
                      letterSpacing: 0.5,
                      color: 'var(--color-text-tertiary)',
                    }}
                  >
                    {section.label}
                  </div>
                )}
                {section.options.map((option) => {
                  index += 1;
                  const i = index;
                  const isActive = i === active;
                  const isSelected = !option.custom && option.value === value;
                  return (
                    <div
                      key={option.custom ? '__custom' : option.value}
                      id={`${listId}-opt-${i}`}
                      data-index={i}
                      role="option"
                      aria-selected={isSelected}
                      onMouseMove={() => active !== i && setActive(i)}
                      onMouseDown={(e) => e.preventDefault()}
                      onClick={() => pick(option)}
                      style={{
                        display: 'flex',
                        alignItems: 'center',
                        gap: 8,
                        padding: '7px 10px',
                        borderRadius: 'var(--radius-sm)',
                        background: isActive ? 'var(--color-surface-200)' : 'transparent',
                        color: isActive || isSelected
                          ? 'var(--color-text-primary)'
                          : 'var(--color-text-secondary)',
                        fontSize: 13,
                        fontWeight: isSelected ? 600 : 400,
                        cursor: 'pointer',
                        borderTop: option.custom && flat.length > 1
                          ? '1px solid var(--color-surface-300)'
                          : 'none',
                        marginTop: option.custom && flat.length > 1 ? 4 : 0,
                      }}
                    >
                      {option.custom ? (
                        <>
                          <Plus size={14} color="var(--color-text-tertiary)" style={{ flexShrink: 0 }} />
                          <span style={{ flex: 1, minWidth: 0, overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }}>
                            Search for “{option.label}”
                          </span>
                          <span style={{ fontSize: 11, color: 'var(--color-text-muted)' }}>custom</span>
                        </>
                      ) : (
                        <>
                          <span style={{ flex: 1, minWidth: 0, overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }}>
                            <Highlight text={option.label} query={query} />
                          </span>
                          {query && (
                            <span style={{ fontSize: 11, color: 'var(--color-text-muted)', whiteSpace: 'nowrap' }}>
                              {option.group}
                            </span>
                          )}
                          {isSelected && (
                            <Check size={14} color="var(--color-brand-300)" style={{ flexShrink: 0 }} />
                          )}
                        </>
                      )}
                    </div>
                  );
                })}
              </div>
            ))}
          </div>
        </div>,
        document.body
      )}
    </div>
  );
}

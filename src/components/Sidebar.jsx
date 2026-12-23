/**
 * EluInstnt — Sidebar Component
 * ===============================
 * Left navigation sidebar with:
 * - EluInstnt branding/logo + theme toggle
 * - Navigation grouped into Lead generation / Outreach / AI tools
 * - Brand-tinted active state with a sliding highlight
 * - A "search running" card that jumps back to a live pipeline
 * - The signed-in account with a sign-out button
 * - Footer with settings + collapse to an icon-only rail (remembered)
 *
 * Styles live in globals.css (.side-*).
 */

import { useEffect, useState } from "react";
import { useLocation, useNavigate } from "react-router-dom";
import { motion } from "framer-motion";
import {
  MapPin,
  BarChart3,
  ChevronRight,
  ChevronsLeft,
  ChevronsRight,
  Mail,
  Send,
  Settings,
  Zap,
  Users,
  Sparkles,
  Briefcase,
  Megaphone,
  Mic,
  Palette,
  LogOut,
} from "lucide-react";
import ThemeToggle from "./ThemeToggle.jsx";
import { useRunningPipelines } from "../lib/useRunningPipelines.js";
import { useAuth } from "../lib/auth.jsx";

// Shortcuts are Electron CommandOrControl accelerators (electron/main.js).
const IS_MAC = /mac/i.test(navigator.platform || navigator.userAgent);
const shortcut = (key) => (IS_MAC ? `⌘${key}` : `Ctrl ${key}`);

const NAV_GROUPS = [
  {
    id: "leadgen",
    label: "Lead generation",
    items: [
      { id: "leads", label: "Leads", icon: Users, path: "/leads" },
      { id: "new-pipeline", label: "New Pipeline", icon: MapPin, path: "/pipeline/new", shortcut: shortcut("N") },
      { id: "stats", label: "Analytics", icon: BarChart3, path: "/stats" },
    ],
  },
  {
    id: "outreach",
    label: "Outreach",
    items: [
      { id: "mailer", label: "Mailer", icon: Mail, path: "/mailer" },
      { id: "send-mail", label: "Send Mail", icon: Send, path: "/send-mail" },
    ],
  },
  {
    id: "ai",
    label: "AI tools",
    items: [
      { id: "quirlbot", label: "Quirlbot", icon: Sparkles, path: "/quirlbot" },
      { id: "freezoner", label: "FreeZoner", icon: Briefcase, path: "/freezoner" },
      { id: "fima", label: "FIMA", icon: Palette, path: "/fima" },
      { id: "autopp", label: "AutoPP", icon: Megaphone, path: "/autopp" },
      { id: "pronunciation", label: "Pronunciation", icon: Mic, path: "/pronunciation" },
    ],
  },
];

const SETTINGS_ITEM = {
  id: "settings",
  label: "Settings",
  icon: Settings,
  path: "/settings",
  shortcut: shortcut(","),
};

const COLLAPSED_KEY = "elu-sidebar-collapsed";

function readCollapsed() {
  try {
    return localStorage.getItem(COLLAPSED_KEY) === "1";
  } catch {
    return false;
  }
}

const capitalize = (s) => (s ? s.charAt(0).toUpperCase() + s.slice(1) : "");
const initials = (user) =>
  (user?.name || user?.email || "?")
    .split(/[\s@._-]+/)
    .filter(Boolean)
    .slice(0, 2)
    .map((part) => part[0].toUpperCase())
    .join("");
const shortPlace = (location) => (location || "").split(",")[0].trim();

function NavItem({ item, active, collapsed, onClick, running = 0 }) {
  const Icon = item.icon;
  return (
    <button
      type="button"
      onClick={onClick}
      className={`side-item${active ? " is-active" : ""}`}
      aria-current={active ? "page" : undefined}
      aria-label={collapsed ? item.label : undefined}
      title={collapsed ? item.label + (item.shortcut ? ` (${item.shortcut})` : "") : undefined}
    >
      {active && (
        <motion.span
          layoutId="side-active"
          className="side-item-bg"
          transition={{ type: "spring", stiffness: 520, damping: 38 }}
        />
      )}
      <Icon className="side-item-icon" size={collapsed ? 18 : 16} strokeWidth={active ? 2.2 : 1.8} />
      {!collapsed && <span className="side-item-label">{item.label}</span>}
      {running > 0 && (
        <span
          className="side-running-dot animate-pulse-glow"
          title={`${running} search${running === 1 ? "" : "es"} running`}
        />
      )}
      {!collapsed && item.shortcut && <kbd className="side-kbd">{item.shortcut}</kbd>}
    </button>
  );
}

// Signed-in account + sign out. Collapsed rail: just the sign-out button.
function UserRow({ user, collapsed, onSignOut }) {
  const label = `Sign out${user?.email ? ` (${user.email})` : ""}`;
  return (
    <div className="side-user">
      {!collapsed && (
        <>
          <span className="side-avatar" aria-hidden="true">
            {initials(user)}
          </span>
          <span className="side-user-text">
            <span className="side-user-name">{user?.name || "Signed in"}</span>
            <span className="side-user-email">{user?.email}</span>
          </span>
        </>
      )}
      <button type="button" className="icon-btn" onClick={onSignOut} aria-label={label} title={label}>
        <LogOut size={14} />
      </button>
    </div>
  );
}

// Shown while a search is still scraping, so leaving the live view never
// makes it look stopped. Click to see every run's progress.
function RunningCard({ runs, onOpen }) {
  const first = runs[0];
  return (
    <button type="button" className="side-running" onClick={onOpen}>
      <span className="side-running-dot animate-pulse-glow" />
      <span className="side-running-text">
        <span className="side-running-title">
          {runs.length === 1 ? "Search running" : `${runs.length} searches running`}
          {runs.length === 1 && first.leads_scraped > 0 && (
            <span className="side-running-count"> · {first.leads_scraped} leads</span>
          )}
        </span>
        <span className="side-running-sub">
          {capitalize(first.business_type)} · {shortPlace(first.location)}
        </span>
      </span>
      <ChevronRight size={14} className="side-running-go" />
    </button>
  );
}

export default function Sidebar() {
  const location = useLocation();
  const navigate = useNavigate();
  const runningPipelines = useRunningPipelines();
  // Signing out flips the session to anonymous; RequireAuth then shows /login.
  const { user, logout } = useAuth();
  const [collapsed, setCollapsed] = useState(readCollapsed);

  useEffect(() => {
    try {
      localStorage.setItem(COLLAPSED_KEY, collapsed ? "1" : "0");
    } catch {
      /* storage unavailable — the choice just won't persist */
    }
  }, [collapsed]);

  // Check if a nav item is active. Any /pipeline/* route (including
  // /pipeline/:id for a running pipeline) counts as "New Pipeline".
  const isActive = (path) => {
    const p = location.pathname;
    if (path === "/leads") {
      return p.startsWith("/leads");
    }
    if (path === "/pipeline/new") {
      return p.startsWith("/pipeline");
    }
    return p.startsWith(path);
  };

  // Hide the running card where the same progress is already on screen.
  const progressOnScreen =
    /^\/pipeline\/\d+/.test(location.pathname) ||
    (location.pathname === "/pipeline/new" &&
      new URLSearchParams(location.search).get("tab") === "running");

  return (
    <aside className={`app-sidebar${collapsed ? " is-collapsed" : ""}`}>
      {/* --- Brand header --- */}
      <div className="side-head">
        <button
          type="button"
          className="side-brand no-drag"
          onClick={() => navigate("/leads")}
          title={collapsed ? "EluInstnt — Leads" : undefined}
          aria-label="EluInstnt — go to Leads"
        >
          <span className="side-logo">
            <Zap size={18} color="white" strokeWidth={2.5} />
          </span>
          {!collapsed && (
            <span className="side-brand-text">
              <span className="side-brand-name">EluInstnt</span>
              <span className="side-brand-sub">Lead engine</span>
            </span>
          )}
        </button>
        <ThemeToggle compact={collapsed} />
      </div>

      {/* --- Navigation --- */}
      <nav className="side-nav" aria-label="Main">
        {NAV_GROUPS.map((group) => (
          <div key={group.id} className="side-group" role="group" aria-label={group.label}>
            {collapsed ? (
              <div className="side-group-rule" aria-hidden="true" />
            ) : (
              <div className="side-group-label">{group.label}</div>
            )}
            {group.items.map((item) => (
              <NavItem
                key={item.id}
                item={item}
                active={isActive(item.path)}
                collapsed={collapsed}
                onClick={() => navigate(item.path)}
                running={item.id === "new-pipeline" ? runningPipelines.length : 0}
              />
            ))}
          </div>
        ))}
      </nav>

      {/* --- Footer --- */}
      <div className="side-foot">
        {!collapsed && runningPipelines.length > 0 && !progressOnScreen && (
          <RunningCard runs={runningPipelines} onOpen={() => navigate("/pipeline/new?tab=running")} />
        )}
        <UserRow user={user} collapsed={collapsed} onSignOut={logout} />
        <div className="side-foot-row">
          <NavItem
            item={SETTINGS_ITEM}
            active={isActive(SETTINGS_ITEM.path)}
            collapsed={collapsed}
            onClick={() => navigate(SETTINGS_ITEM.path)}
          />
          <button
            type="button"
            className="side-collapse"
            onClick={() => setCollapsed((c) => !c)}
            aria-label={collapsed ? "Expand menu" : "Collapse menu"}
            aria-expanded={!collapsed}
            title={collapsed ? "Expand menu" : "Collapse menu"}
          >
            {collapsed ? <ChevronsRight size={16} /> : <ChevronsLeft size={16} />}
          </button>
        </div>
      </div>
    </aside>
  );
}

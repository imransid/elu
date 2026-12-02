/**
 * EluInstnt — Sidebar Component
 * ===============================
 * Left navigation sidebar with:
 * - EluInstnt branding/logo
 * - Navigation links with icons
 * - Active state highlighting
 * - Bottom section with settings + stats
 *
 * Inspired by Linear / Arc sidebar design.
 */

import { useLocation, useNavigate } from "react-router-dom";
import { motion } from "framer-motion";
import {
  MapPin,
  BarChart3,
  Mail,
  Settings,
  Zap,
  Users,
  Sparkles,
  Briefcase,
  Megaphone,
  Mic,
  Palette,
} from "lucide-react";

// Navigation items configuration
const NAV_ITEMS = [
  {
    id: "leads",
    label: "Leads",
    icon: Users,
    path: "/leads",
    shortcut: null,
  },
  {
    id: "new-pipeline",
    label: "New Pipeline",
    icon: MapPin,
    path: "/pipeline/new",
    shortcut: "⌘N",
  },
  {
    id: "stats",
    label: "Analytics",
    icon: BarChart3,
    path: "/stats",
    shortcut: null,
  },
  {
    id: "mailer",
    label: "Mailer",
    icon: Mail,
    path: "/mailer",
    shortcut: null,
  },
  {
    id: "quirlbot",
    label: "QUIRLBOT",
    icon: Sparkles,
    path: "/quirlbot",
    shortcut: null,
  },
  {
    id: "freezoner",
    label: "FreeZoner",
    icon: Briefcase,
    path: "/freezoner",
    shortcut: null,
  },
  {
    id: "fima",
    label: "FIMA",
    icon: Palette,
    path: "/fima",
    shortcut: null,
  },
  {
    id: "autopp",
    label: "AutoPP",
    icon: Megaphone,
    path: "/autopp",
    shortcut: null,
  },
  {
    id: "pronunciation",
    label: "Pronunciation",
    icon: Mic,
    path: "/pronunciation",
    shortcut: null,
  },
];

const BOTTOM_ITEMS = [
  {
    id: "settings",
    label: "Settings",
    icon: Settings,
    path: "/settings",
    shortcut: "⌘,",
  },
];

export default function Sidebar() {
  const location = useLocation();
  const navigate = useNavigate();

  // Check if a nav item is active. Any /pipeline/* route (including
  // /pipeline/:id for a running pipeline) counts as "New Pipeline".
  const isActive = (path) => {
    const p = location.pathname;
    if (path === "/leads") {
      return p === "/" || p.startsWith("/leads");
    }
    if (path === "/pipeline/new") {
      return p.startsWith("/pipeline");
    }
    return p.startsWith(path);
  };

  return (
    <aside className="app-sidebar">
      {/* --- Brand Header --- */}
      <div
        style={{
          padding: "8px 16px 20px",
          borderBottom: "1px solid var(--color-surface-300)",
        }}
      >
        <div
          style={{
            display: "flex",
            alignItems: "center",
            gap: "10px",
            cursor: "pointer",
          }}
          onClick={() => navigate("/leads")}
          className="no-drag"
        >
          {/* Logo icon */}
          <div
            style={{
              width: 32,
              height: 32,
              borderRadius: "var(--radius-md)",
              background:
                "linear-gradient(135deg, var(--color-brand-500), var(--color-brand-700))",
              display: "flex",
              alignItems: "center",
              justifyContent: "center",
              boxShadow: "var(--shadow-glow)",
            }}
          >
            <Zap size={18} color="white" strokeWidth={2.5} />
          </div>

          {/* Brand name */}
          <div>
            <div
              style={{
                fontSize: "15px",
                fontWeight: 700,
                color: "var(--color-text-primary)",
                letterSpacing: "-0.3px",
              }}
            >
              EluInstnt
            </div>
            <div
              style={{
                fontSize: "10px",
                color: "var(--color-text-muted)",
                textTransform: "uppercase",
                letterSpacing: "0.5px",
              }}
            >
              Lead Engine
            </div>
          </div>
        </div>
      </div>

      {/* --- Main Navigation --- */}
      <nav
        style={{
          flex: 1,
          padding: "12px 8px",
          display: "flex",
          flexDirection: "column",
          gap: "2px",
        }}
      >
        {NAV_ITEMS.map((item) => {
          const Icon = item.icon;
          const active = isActive(item.path);

          return (
            <motion.button
              key={item.id}
              onClick={() => navigate(item.path)}
              whileTap={{ scale: 0.98 }}
              style={{
                display: "flex",
                alignItems: "center",
                gap: "10px",
                width: "100%",
                padding: "8px 12px",
                border: "none",
                borderRadius: "var(--radius-md)",
                cursor: "pointer",
                fontSize: "13px",
                fontWeight: active ? 600 : 400,
                fontFamily: "var(--font-sans)",
                color: active
                  ? "var(--color-text-primary)"
                  : "var(--color-text-secondary)",
                background: active ? "var(--color-surface-300)" : "transparent",
                transition: "all 0.15s ease",
                position: "relative",
              }}
              onMouseEnter={(e) => {
                if (!active)
                  e.currentTarget.style.background = "var(--color-surface-200)";
              }}
              onMouseLeave={(e) => {
                if (!active) e.currentTarget.style.background = "transparent";
              }}
            >
              <Icon size={16} strokeWidth={active ? 2.2 : 1.8} />
              <span style={{ flex: 1, textAlign: "left" }}>{item.label}</span>
              {item.shortcut && (
                <span
                  style={{
                    fontSize: "10px",
                    color: "var(--color-text-muted)",
                    fontFamily: "var(--font-sans)",
                  }}
                >
                  {item.shortcut}
                </span>
              )}
              {active && (
                <motion.div
                  layoutId="sidebar-indicator"
                  style={{
                    position: "absolute",
                    left: 0,
                    top: "50%",
                    transform: "translateY(-50%)",
                    width: 3,
                    height: 16,
                    borderRadius: 2,
                    background: "var(--color-brand-500)",
                  }}
                  transition={{ type: "spring", stiffness: 500, damping: 30 }}
                />
              )}
            </motion.button>
          );
        })}
      </nav>

      {/* --- Bottom Section --- */}
      <div
        style={{
          padding: "8px",
          borderTop: "1px solid var(--color-surface-300)",
        }}
      >
        {BOTTOM_ITEMS.map((item) => {
          const Icon = item.icon;
          const active = isActive(item.path);

          return (
            <motion.button
              key={item.id}
              onClick={() => navigate(item.path)}
              whileTap={{ scale: 0.98 }}
              style={{
                display: "flex",
                alignItems: "center",
                gap: "10px",
                width: "100%",
                padding: "8px 12px",
                border: "none",
                borderRadius: "var(--radius-md)",
                cursor: "pointer",
                fontSize: "13px",
                fontWeight: active ? 600 : 400,
                fontFamily: "var(--font-sans)",
                color: active
                  ? "var(--color-text-primary)"
                  : "var(--color-text-secondary)",
                background: active ? "var(--color-surface-300)" : "transparent",
                transition: "all 0.15s ease",
              }}
              onMouseEnter={(e) => {
                if (!active)
                  e.currentTarget.style.background = "var(--color-surface-200)";
              }}
              onMouseLeave={(e) => {
                if (!active) e.currentTarget.style.background = "transparent";
              }}
            >
              <Icon size={16} strokeWidth={active ? 2.2 : 1.8} />
              <span style={{ flex: 1, textAlign: "left" }}>{item.label}</span>
              {item.shortcut && (
                <span
                  style={{
                    fontSize: "10px",
                    color: "var(--color-text-muted)",
                  }}
                >
                  {item.shortcut}
                </span>
              )}
            </motion.button>
          );
        })}
      </div>
    </aside>
  );
}

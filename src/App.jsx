/**
 * EluInstnt — App Root Component
 * ================================
 * Sets up React Router with lazy-loaded screens.
 * Handles keyboard shortcuts from Electron main process.
 * Shows splash screen while backend boots, then navigates to home.
 *
 *
 */

import { useState, useEffect, Suspense, lazy } from "react";
import { BrowserRouter, Routes, Route, useNavigate } from "react-router-dom";
import { AnimatePresence } from "framer-motion";
import { checkHealth } from "./api/client.js";
import Sidebar from "./components/Sidebar.jsx";
import ErrorBoundary from "./components/ErrorBoundary.jsx";
import { ConfirmProvider } from "./components/ConfirmDialog.jsx";
import Mailer from "./screens/Mailer.jsx";

// --- Lazy-loaded screens (keeps initial bundle small for 8GB RAM) ---
const Splash = lazy(() => import("./screens/Splash.jsx"));
const MapPicker = lazy(() => import("./screens/MapPicker.jsx"));
const PipelineLive = lazy(() => import("./screens/PipelineLive.jsx"));
const LeadsDashboard = lazy(() => import("./screens/LeadsDashboard.jsx"));
const LeadDetail = lazy(() => import("./screens/LeadDetail.jsx"));
const Settings = lazy(() => import("./screens/Settings.jsx"));
const Stats = lazy(() => import("./screens/Stats.jsx"));
const Quirlbot = lazy(() => import("./screens/Quirlbot.jsx"));
const FreeZoner = lazy(() => import("./screens/FreeZonerHub.jsx"));
const AutoPP = lazy(() => import("./screens/AutoPP.jsx"));
const Pronunciation = lazy(() => import("./screens/Pronunciation.jsx"));
const Fima = lazy(() => import("./screens/Fima.jsx"));
const SendMail = lazy(() => import("./screens/SendMail.jsx"));

// Simple loading fallback for lazy-loaded screens
function ScreenLoader() {
  return (
    <div
      style={{
        display: "flex",
        alignItems: "center",
        justifyContent: "center",
        height: "100%",
        color: "var(--color-text-tertiary)",
        fontSize: "13px",
        gap: "8px",
      }}
    >
      <div
        className="skeleton"
        style={{ width: 16, height: 16, borderRadius: "50%" }}
      />
      Loading...
    </div>
  );
}

/**
 * Inner app component that has access to router hooks.
 * Manages the splash → main app transition.
 */
function AppContent() {
  const navigate = useNavigate();
  const [backendReady, setBackendReady] = useState(false);
  const [showSplash, setShowSplash] = useState(true);

  // --- Poll backend health on startup ---
  // IMPORTANT: track both the interval AND the exit timeout so React 18
  // <StrictMode>'s double-invoked effects don't leak a stale setTimeout
  // that later overrides whatever tab the user has already navigated to.
  useEffect(() => {
    let attempts = 0;
    const maxAttempts = 60; // 30 seconds max wait
    let exitTimeout = null;

    const pollHealth = setInterval(async () => {
      attempts++;
      try {
        await checkHealth();
        clearInterval(pollHealth);
        setBackendReady(true);
        // Small delay for smooth splash exit animation. We do NOT force
        // navigate('/') — the Router already renders whatever path is
        // active, and forcing it steals the user's current tab.
        exitTimeout = setTimeout(() => {
          setShowSplash(false);
        }, 800);
      } catch {
        if (attempts >= maxAttempts) {
          clearInterval(pollHealth);
          console.error("[EluInstnt] Backend failed to start after 30s");
        }
      }
    }, 500);

    return () => {
      clearInterval(pollHealth);
      if (exitTimeout) clearTimeout(exitTimeout);
    };
  }, []);

  // --- Listen for keyboard shortcuts from Electron ---
  useEffect(() => {
    if (!window.electronAPI) return;

    const cleanup = window.electronAPI.onShortcut((action) => {
      switch (action) {
        case "new-pipeline":
          navigate("/pipeline/new");
          break;
        case "search-leads":
          // Focus the search input on the dashboard
          const searchInput = document.querySelector("#leads-search");
          if (searchInput) searchInput.focus();
          else navigate("/leads");
          break;
        case "open-settings":
          navigate("/settings");
          break;
      }
    });

    return cleanup;
  }, [navigate]);

  // --- Show splash while backend boots ---
  if (showSplash) {
    return (
      <Suspense fallback={<ScreenLoader />}>
        <Splash ready={backendReady} />
      </Suspense>
    );
  }

  // --- Main app layout with sidebar + content ---
  return (
    <>
      {/* Drag region for macOS title bar */}
      <div className="app-drag-region" />

      <div className="app-layout">
        <Sidebar />
        <main className="app-main">
          <AnimatePresence mode="wait">
            <Suspense fallback={<ScreenLoader />}>
              <Routes>
                <Route path="/" element={<LeadsDashboard />} />
                <Route path="/leads" element={<LeadsDashboard />} />
                <Route path="/leads/:id" element={<LeadDetail />} />
                <Route path="/pipeline/new" element={<MapPicker />} />
                <Route path="/pipeline/:id" element={<PipelineLive />} />
                <Route path="/settings" element={<Settings />} />
                <Route path="/stats" element={<Stats />} />
                <Route path="/mailer" element={<Mailer />} />
                <Route path="/send-mail" element={<SendMail />} />
                <Route path="/quirlbot" element={<Quirlbot />} />
                <Route path="/freezoner" element={<FreeZoner />} />
                <Route path="/autopp" element={<AutoPP />} />
                <Route path="/pronunciation" element={<Pronunciation />} />
                <Route path="/fima" element={<Fima />} />
              </Routes>
            </Suspense>
          </AnimatePresence>
        </main>
      </div>
    </>
  );
}

/**
 * App root — wraps everything in BrowserRouter.
 */
export default function App() {
  return (
    <ErrorBoundary>
      <BrowserRouter>
        <ConfirmProvider>
          <AppContent />
        </ConfirmProvider>
      </BrowserRouter>
    </ErrorBoundary>
  );
}

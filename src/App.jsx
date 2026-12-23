/**
 * EluInstnt — App Root Component
 * ================================
 * Sets up React Router with lazy-loaded screens.
 *
 * Public:     /        Home (landing page with the three.js globe)
 *             /login   Sign-in
 * Signed in:  every dashboard screen, inside the sidebar shell. <RequireAuth>
 *             shows the splash while a saved session is verified (the backend
 *             may still be booting) and sends anonymous visitors to /login.
 *
 * Handles keyboard shortcuts from the Electron main process.
 */

import { useEffect, Suspense, lazy } from "react";
import { BrowserRouter, Navigate, Outlet, Routes, Route, useLocation, useNavigate } from "react-router-dom";
import { AnimatePresence } from "framer-motion";
import Sidebar from "./components/Sidebar.jsx";
import ErrorBoundary from "./components/ErrorBoundary.jsx";
import { ConfirmProvider } from "./components/ConfirmDialog.jsx";
import { AuthProvider, useAuth } from "./lib/auth.jsx";
import Mailer from "./screens/Mailer.jsx";

// --- Lazy-loaded screens (keeps initial bundle small for 8GB RAM) ---
const Home = lazy(() => import("./screens/Home.jsx"));
const Login = lazy(() => import("./screens/Login.jsx"));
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
 * The signed-in layout: sidebar + the active dashboard screen.
 */
function AppShell() {
  const navigate = useNavigate();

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

  return (
    <>
      {/* Drag region for macOS title bar */}
      <div className="app-drag-region" />

      <div className="app-layout">
        <Sidebar />
        <main className="app-main">
          <AnimatePresence mode="wait">
            <Suspense fallback={<ScreenLoader />}>
              <Outlet />
            </Suspense>
          </AnimatePresence>
        </main>
      </div>
    </>
  );
}

/**
 * Gate for the dashboard routes. While a saved session is being verified the
 * splash shows (it doubles as the "backend is starting" screen).
 */
function RequireAuth() {
  const { status } = useAuth();
  const location = useLocation();

  if (status === "checking") return <Splash ready={false} />;
  if (status !== "authed") return <Navigate to="/login" replace state={{ from: location }} />;
  return <AppShell />;
}

function AppRoutes() {
  return (
    <Suspense fallback={<ScreenLoader />}>
      <Routes>
        <Route path="/" element={<Home />} />
        <Route path="/login" element={<Login />} />
        <Route element={<RequireAuth />}>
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
        </Route>
        <Route path="*" element={<Navigate to="/" replace />} />
      </Routes>
    </Suspense>
  );
}

/**
 * App root — wraps everything in BrowserRouter.
 */
export default function App() {
  return (
    <ErrorBoundary>
      <BrowserRouter>
        <AuthProvider>
          <ConfirmProvider>
            <AppRoutes />
          </ConfirmProvider>
        </AuthProvider>
      </BrowserRouter>
    </ErrorBoundary>
  );
}

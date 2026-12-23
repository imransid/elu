/**
 * EluInstnt — Login
 * ==================
 * Split screen: the lead globe with a short pitch on the left, the sign-in
 * card on the right. A successful sign-in returns to the page that sent the
 * user here (RequireAuth passes it as location.state.from), else /leads.
 *
 * The backend may still be booting when this opens, so /health is polled
 * until it answers and the card shows its status.
 *
 * Styles live in src/styles/landing.css (.auth-*).
 */

import { useEffect, useRef, useState } from "react";
import { Link, Navigate, useLocation, useNavigate } from "react-router-dom";
import { MotionConfig, motion, useAnimationControls } from "framer-motion";
import {
  AlertCircle,
  ArrowLeft,
  ArrowRight,
  CheckCircle2,
  Eye,
  EyeOff,
  Loader2,
  Lock,
  Mail,
  Zap,
} from "lucide-react";
import GlobeScene from "../components/GlobeScene.jsx";
import ThemeToggle from "../components/ThemeToggle.jsx";
import { checkHealth } from "../api/client.js";
import { useAuth } from "../lib/auth.jsx";
import "../styles/landing.css";

const BOLT_FUSION_URL = "https://boltfusiontech.com/";

const PITCH = [
  "Map-based lead discovery across three sources",
  "Verified emails, AI-written outreach, tracked replies",
  "Runs locally — keys encrypted at rest",
];

// Poll /health until the backend answers (it may still be starting).
function useBackendReady() {
  const [ready, setReady] = useState(false);

  useEffect(() => {
    if (ready) return undefined;
    let cancelled = false;
    let timer = null;
    const poll = async () => {
      try {
        await checkHealth();
        if (!cancelled) setReady(true);
      } catch {
        if (!cancelled) timer = setTimeout(poll, 1500);
      }
    };
    poll();
    return () => {
      cancelled = true;
      clearTimeout(timer);
    };
  }, [ready]);

  return [ready, setReady];
}

function errorMessage(err) {
  if (!err.response) return "Can't reach the EluInstnt backend. Make sure it's running, then try again.";
  return err.response.data?.detail || "Sign-in failed. Please try again.";
}

export default function Login() {
  const navigate = useNavigate();
  const location = useLocation();
  const { status, login } = useAuth();
  const [backendReady, setBackendReady] = useBackendReady();
  const shake = useAnimationControls();
  const emailRef = useRef(null);

  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const [remember, setRemember] = useState(true);
  const [showPassword, setShowPassword] = useState(false);
  const [capsLock, setCapsLock] = useState(false);
  const [submitting, setSubmitting] = useState(false);
  const [error, setError] = useState("");

  const from = location.state?.from;
  const target = from ? `${from.pathname}${from.search || ""}` : "/leads";

  useEffect(() => {
    emailRef.current?.focus();
  }, []);

  if (status === "authed") return <Navigate to={target} replace />;

  const onSubmit = async (e) => {
    e.preventDefault();
    if (submitting) return;
    if (!email.trim() || !password) {
      setError("Enter your email and password.");
      shake.start({ x: [0, -8, 8, -5, 5, 0], transition: { duration: 0.4 } });
      return;
    }
    setSubmitting(true);
    setError("");
    try {
      await login(email.trim(), password, remember);
      navigate(target, { replace: true });
    } catch (err) {
      if (!err.response) setBackendReady(false);
      setError(errorMessage(err));
      setPassword("");
      shake.start({ x: [0, -8, 8, -5, 5, 0], transition: { duration: 0.4 } });
    } finally {
      setSubmitting(false);
    }
  };

  const onPasswordKey = (e) => setCapsLock(e.getModifierState?.("CapsLock") ?? false);
  const year = new Date().getFullYear();

  return (
    <MotionConfig reducedMotion="user">
      <div className="auth-page">
        <div className="app-drag-region" />

        {/* --- Visual panel --- */}
        <section className="auth-visual">
          <Link to="/" className="landing-brand auth-brand" aria-label="EluInstnt — home">
            <span className="side-logo">
              <Zap size={18} color="white" strokeWidth={2.5} />
            </span>
            <span className="side-brand-text">
              <span className="side-brand-name">EluInstnt</span>
              <span className="side-brand-sub">Lead engine</span>
            </span>
          </Link>

          <div className="auth-globe">
            <div className="landing-hero-glow" />
            <GlobeScene density={3200} fit={0.52} />
          </div>

          <motion.div
            className="auth-visual-copy"
            initial={{ opacity: 0, y: 16 }}
            animate={{ opacity: 1, y: 0 }}
            transition={{ delay: 0.2, duration: 0.6, ease: [0.16, 1, 0.3, 1] }}
          >
            <h2>
              Your lead engine is <span className="landing-gradient-text">warmed up.</span>
            </h2>
            <p>Sign in to pick up where you left off — pipelines, drafts and replies are waiting.</p>
            <ul>
              {PITCH.map((line) => (
                <li key={line}>
                  <CheckCircle2 size={15} />
                  {line}
                </li>
              ))}
            </ul>
          </motion.div>
        </section>

        {/* --- Sign-in panel --- */}
        <section className="auth-panel">
          <div className="auth-panel-top">
            <Link to="/" className="btn btn-ghost">
              <ArrowLeft size={15} />
              Back to home
            </Link>
            <ThemeToggle />
          </div>

          <motion.div
            className="auth-card-wrap"
            initial={{ opacity: 0, y: 20 }}
            animate={{ opacity: 1, y: 0 }}
            transition={{ duration: 0.6, ease: [0.16, 1, 0.3, 1] }}
          >
            <motion.form className="glass-card auth-card" onSubmit={onSubmit} animate={shake} noValidate>
              <div className="auth-card-head">
                <span className="side-logo auth-card-logo">
                  <Zap size={20} color="white" strokeWidth={2.5} />
                </span>
                <h1>Welcome back</h1>
                <p>Sign in to open your EluInstnt dashboard.</p>
              </div>

              <label className="auth-label" htmlFor="login-email">
                Email
              </label>
              <div className="auth-field">
                <Mail size={15} className="auth-field-icon" />
                <input
                  ref={emailRef}
                  id="login-email"
                  type="email"
                  className="input"
                  autoComplete="username"
                  placeholder="you@company.com"
                  value={email}
                  onChange={(e) => setEmail(e.target.value)}
                  disabled={submitting}
                />
              </div>

              <label className="auth-label" htmlFor="login-password">
                Password
              </label>
              <div className="auth-field">
                <Lock size={15} className="auth-field-icon" />
                <input
                  id="login-password"
                  type={showPassword ? "text" : "password"}
                  className="input"
                  autoComplete="current-password"
                  placeholder="Your password"
                  value={password}
                  onChange={(e) => setPassword(e.target.value)}
                  onKeyUp={onPasswordKey}
                  onKeyDown={onPasswordKey}
                  disabled={submitting}
                />
                <button
                  type="button"
                  className="auth-eye"
                  onClick={() => setShowPassword((v) => !v)}
                  aria-label={showPassword ? "Hide password" : "Show password"}
                  title={showPassword ? "Hide password" : "Show password"}
                >
                  {showPassword ? <EyeOff size={15} /> : <Eye size={15} />}
                </button>
              </div>
              {capsLock && <div className="auth-hint">Caps Lock is on</div>}

              <label className="auth-remember">
                <input type="checkbox" checked={remember} onChange={(e) => setRemember(e.target.checked)} />
                <span>Keep me signed in for 30 days</span>
              </label>

              {error && (
                <div className="auth-error" role="alert">
                  <AlertCircle size={15} />
                  {error}
                </div>
              )}

              <button type="submit" className="btn btn-primary auth-submit" disabled={submitting}>
                {submitting ? (
                  <>
                    <Loader2 size={15} className="ai-spin" />
                    Signing in…
                  </>
                ) : (
                  <>
                    Sign in
                    <ArrowRight size={15} />
                  </>
                )}
              </button>

              <div className={`auth-status${backendReady ? " is-online" : ""}`}>
                <span className={`auth-status-dot${backendReady ? "" : " animate-pulse-glow"}`} />
                {backendReady ? "Backend online" : "Connecting to the backend…"}
              </div>
            </motion.form>
          </motion.div>

          <footer className="auth-foot">
            © {year} EluInstnt · Developed by{" "}
            <a href={BOLT_FUSION_URL} target="_blank" rel="noopener noreferrer" className="landing-credit">
              Bolt Fusion Tech
            </a>
          </footer>
        </section>
      </div>
    </MotionConfig>
  );
}

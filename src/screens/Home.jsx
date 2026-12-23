/**
 * EluInstnt — Home (public landing page)
 * ========================================
 * The first screen at "/": what EluInstnt does, with the three.js lead globe
 * (components/GlobeScene.jsx) as the hero. "Sign in" goes to /login; when a
 * session already exists the button opens the dashboard instead.
 *
 * Sections: nav · hero · stat tiles · features · how it works · AI tools ·
 * security · call to action · footer (credits Bolt Fusion Tech).
 *
 * The page scrolls inside .landing (body is overflow:hidden app-wide).
 * Styles live in src/styles/landing.css (.landing-*), shared with Login.
 */

import { useCallback, useEffect, useRef, useState } from "react";
import { Link, useNavigate } from "react-router-dom";
import { AnimatePresence, MotionConfig, motion, useReducedMotion } from "framer-motion";
import {
  ArrowRight,
  BarChart3,
  Briefcase,
  CheckCircle2,
  Cpu,
  Database,
  ExternalLink,
  HardDrive,
  KeyRound,
  Lock,
  MailCheck,
  MapPin,
  Megaphone,
  Mic,
  MousePointer2,
  Palette,
  PenLine,
  Radar,
  ScanSearch,
  Send,
  ShieldCheck,
  Sparkles,
  Wallet,
  Zap,
} from "lucide-react";
import GlobeScene from "../components/GlobeScene.jsx";
import ThemeToggle from "../components/ThemeToggle.jsx";
import { useAuth } from "../lib/auth.jsx";
import "../styles/landing.css";

const BOLT_FUSION_URL = "https://boltfusiontech.com/";

const NAV_LINKS = [
  { id: "features", label: "Features" },
  { id: "how", label: "How it works" },
  { id: "tools", label: "AI tools" },
  { id: "security", label: "Security" },
];

const STATS = [
  { icon: MapPin, tint: "brand", value: "3 lead sources", label: "Google Maps · OpenStreetMap · Overture" },
  { icon: Cpu, tint: "cyan", value: "3 AI providers", label: "Gemini · Claude · local Ollama" },
  { icon: MailCheck, tint: "green", value: "4-touch follow-ups", label: "Sequences that stop when a lead replies" },
  { icon: HardDrive, tint: "amber", value: "Local-first", label: "Runs on your machine, your own database" },
];

const FEATURES = [
  {
    icon: MapPin,
    tint: "brand",
    title: "Map-based lead discovery",
    body: "Draw an area, pick a business type, and the pipeline pulls every match from Google Maps, OpenStreetMap and Overture — deduplicated across runs.",
    tags: ["Area search", "Dedupe"],
  },
  {
    icon: ScanSearch,
    tint: "cyan",
    title: "Enrichment & verification",
    body: "Websites and sitemaps are crawled for emails and phone numbers, then verified, so you only write to inboxes that exist.",
    tags: ["Emails", "Phones", "Signals"],
  },
  {
    icon: PenLine,
    tint: "brand",
    title: "AI-written outreach",
    body: "Every lead gets a researched, on-brand email or WhatsApp message written by Gemini, Claude or a local Ollama model — your pick per task.",
    tags: ["Per-lead research", "Templates"],
  },
  {
    icon: Send,
    tint: "green",
    title: "Multi-account sending",
    body: "Send from several SMTP accounts with daily caps, warm-up ramps and throttling built in. Every message is logged against its lead.",
    tags: ["Daily caps", "Warm-up"],
  },
  {
    icon: MailCheck,
    tint: "amber",
    title: "Tracking & follow-ups",
    body: "Open tracking, IMAP reply detection and multi-touch follow-up sequences that stop the moment someone answers.",
    tags: ["Opens", "Replies", "Sequences"],
  },
  {
    icon: BarChart3,
    tint: "cyan",
    title: "Analytics & CRM sync",
    body: "See leads, sends, opens and replies at a glance, export to Excel or CSV, or sync every lead to a Google Sheets CRM.",
    tags: ["Funnel", "XLSX / CSV", "Sheets"],
  },
];

const STEPS = [
  { icon: MousePointer2, title: "Pick a place", body: "Drop a pin or draw an area on the map and choose the kind of business you want." },
  { icon: Radar, title: "Run the pipeline", body: "EluInstnt scrapes, dedupes and enriches every lead while you watch it live." },
  { icon: Sparkles, title: "Review AI drafts", body: "Personal emails are drafted from each lead's own website. Approve, tweak or regenerate." },
  { icon: Send, title: "Send & follow up", body: "Send in bulk within safe limits; replies are tracked and follow-ups stop on their own." },
];

const TOOLS = [
  {
    icon: Sparkles,
    name: "Quirlbot",
    body: "Humanizes AI text with an editable playbook of banned phrases and techniques, so outreach reads like you wrote it.",
    wide: true,
    sample: {
      before: "I hope this email finds you well. I wanted to reach out to discuss an exciting opportunity…",
      after: "Saw the new patio seating at Rosa's — it looked packed on Saturday. Quick idea for the weekday lull…",
    },
  },
  { icon: Briefcase, name: "FreeZoner", body: "Matches freelance job posts to your profile, drafts proposals and keeps client conversations in one place." },
  { icon: Palette, name: "FIMA", body: "A chat-driven design studio that builds a page, screenshots it, critiques it and fixes what it finds." },
  { icon: Megaphone, name: "AutoPP", body: "A daily social-post engine for LinkedIn and Facebook — researched, written and scheduled." },
  { icon: Mic, name: "Pronunciation", body: "Say a word, and an AI accent coach that actually hears you explains exactly what to fix." },
];

const SECURITY = [
  { icon: Database, text: "Local PostgreSQL database — your leads stay on your machine" },
  { icon: KeyRound, text: "API keys encrypted at rest (Fernet / AES)" },
  { icon: Lock, text: "Password-protected dashboard sign-in" },
  { icon: HardDrive, text: "One-click database backup & restore" },
  { icon: ShieldCheck, text: "Unsubscribe links and a suppression list built in" },
  { icon: Wallet, text: "Monthly AI budget caps per provider" },
];

const PIPELINE_STAGES = [
  { icon: MapPin, label: "Scrape" },
  { icon: ScanSearch, label: "Enrich" },
  { icon: PenLine, label: "Write" },
  { icon: Send, label: "Send" },
];

const BUSINESSES = [
  "Dental clinic",
  "Coffee roaster",
  "Law firm",
  "Fitness studio",
  "Real estate agency",
  "Bakery",
  "Auto repair shop",
  "Boutique hotel",
  "Yoga studio",
  "Accounting firm",
  "Florist",
  "Architecture studio",
];

const OUTCOMES = ["Email verified", "Phone found", "Draft ready", "Reply received", "Follow-up sent"];

const pick = (list) => list[Math.floor(Math.random() * list.length)];

const reveal = {
  initial: { opacity: 0, y: 24 },
  whileInView: { opacity: 1, y: 0 },
  viewport: { once: true, amount: 0.2 },
  transition: { duration: 0.6, ease: [0.16, 1, 0.3, 1] },
};

function Brand({ onClick }) {
  return (
    <button type="button" className="landing-brand" onClick={onClick} aria-label="EluInstnt — back to top">
      <span className="side-logo">
        <Zap size={18} color="white" strokeWidth={2.5} />
      </span>
      <span className="side-brand-text">
        <span className="side-brand-name">EluInstnt</span>
        <span className="side-brand-sub">Lead engine</span>
      </span>
    </button>
  );
}

function SectionHead({ eyebrow, title, sub }) {
  return (
    <motion.div className="landing-section-head" {...reveal}>
      <span className="landing-eyebrow">{eyebrow}</span>
      <h2 className="landing-h2">{title}</h2>
      {sub && <p className="landing-sub">{sub}</p>}
    </motion.div>
  );
}

// Cycles through the pipeline stages under the globe.
function PipelineTicker() {
  const reduce = useReducedMotion();
  const [active, setActive] = useState(0);

  useEffect(() => {
    if (reduce) return undefined;
    const id = setInterval(() => setActive((i) => (i + 1) % PIPELINE_STAGES.length), 1800);
    return () => clearInterval(id);
  }, [reduce]);

  return (
    <div className="landing-ticker">
      <div className="landing-ticker-head">
        <span className="side-running-dot animate-pulse-glow" />
        Pipeline running
        <span className="landing-ticker-sub">Dental clinics · Austin</span>
      </div>
      <div className="landing-ticker-stages">
        {PIPELINE_STAGES.map(({ icon: Icon, label }, i) => (
          <div
            key={label}
            className={`landing-ticker-stage${i === active ? " is-active" : ""}${i < active ? " is-done" : ""}`}
          >
            <Icon size={13} />
            {label}
          </div>
        ))}
      </div>
      <div className="landing-ticker-bar">
        <motion.span
          animate={{ width: `${((active + 1) / PIPELINE_STAGES.length) * 100}%` }}
          transition={{ duration: 0.6, ease: "easeOut" }}
        />
      </div>
    </div>
  );
}

export default function Home() {
  const navigate = useNavigate();
  const { status, user } = useAuth();
  const scrollRef = useRef(null);
  const lastToastAt = useRef(0);
  const [scrolled, setScrolled] = useState(false);
  const [toasts, setToasts] = useState([]);

  const signedIn = status !== "anon";
  const dashboardLabel = signedIn ? "Open dashboard" : "Sign in";
  const goDashboard = () => navigate(signedIn ? "/leads" : "/login");

  const scrollTo = (id) => {
    const el = id ? document.getElementById(id) : null;
    if (el) el.scrollIntoView({ behavior: "smooth", block: "start" });
    else scrollRef.current?.scrollTo({ top: 0, behavior: "smooth" });
  };

  useEffect(() => {
    const el = scrollRef.current;
    if (!el) return undefined;
    const onScroll = () => setScrolled(el.scrollTop > 8);
    el.addEventListener("scroll", onScroll, { passive: true });
    return () => el.removeEventListener("scroll", onScroll);
  }, []);

  // A lead arc landed on the globe → show a "lead found" card (throttled).
  const onArrive = useCallback(({ city }) => {
    const now = Date.now();
    if (now - lastToastAt.current < 1600) return;
    lastToastAt.current = now;
    const toast = { id: now, city, business: pick(BUSINESSES), outcome: pick(OUTCOMES) };
    setToasts((list) => [toast, ...list].slice(0, 3));
    setTimeout(() => setToasts((list) => list.filter((t) => t.id !== toast.id)), 4200);
  }, []);

  const year = new Date().getFullYear();

  return (
    <MotionConfig reducedMotion="user">
      <div className="landing" ref={scrollRef}>
        <div className="app-drag-region" />

        {/* --- Nav --- */}
        <header className={`landing-nav${scrolled ? " is-scrolled" : ""}`}>
          <div className="landing-container landing-nav-inner">
            <Brand onClick={() => scrollTo(null)} />
            <nav className="landing-nav-links" aria-label="Sections">
              {NAV_LINKS.map((link) => (
                <button key={link.id} type="button" onClick={() => scrollTo(link.id)}>
                  {link.label}
                </button>
              ))}
            </nav>
            <div className="landing-nav-actions">
              <ThemeToggle />
              <button type="button" className="btn btn-primary" onClick={goDashboard}>
                {dashboardLabel}
                <ArrowRight size={15} />
              </button>
            </div>
          </div>
        </header>

        {/* --- Hero --- */}
        <section className="landing-hero">
          <div className="landing-container landing-hero-grid">
            <div className="landing-hero-copy">
              <motion.span
                className="landing-pill"
                initial={{ opacity: 0, y: 12 }}
                animate={{ opacity: 1, y: 0 }}
                transition={{ duration: 0.5 }}
              >
                <span className="landing-pill-dot" />
                Local-first · AI-powered outreach
              </motion.span>

              <motion.h1
                className="landing-h1"
                initial={{ opacity: 0, y: 18 }}
                animate={{ opacity: 1, y: 0 }}
                transition={{ delay: 0.08, duration: 0.7, ease: [0.16, 1, 0.3, 1] }}
              >
                Find the leads.
                <br />
                Write the email.
                <br />
                <span className="landing-gradient-text">Land the reply.</span>
              </motion.h1>

              <motion.p
                className="landing-lead"
                initial={{ opacity: 0, y: 18 }}
                animate={{ opacity: 1, y: 0 }}
                transition={{ delay: 0.18, duration: 0.7, ease: [0.16, 1, 0.3, 1] }}
              >
                EluInstnt pulls businesses straight off the map, enriches them with verified emails and phone
                numbers, and drafts personal outreach with AI — then sends, tracks and follows up for you. One
                desktop app, running on your machine.
              </motion.p>

              <motion.div
                className="landing-cta-row"
                initial={{ opacity: 0, y: 18 }}
                animate={{ opacity: 1, y: 0 }}
                transition={{ delay: 0.28, duration: 0.7, ease: [0.16, 1, 0.3, 1] }}
              >
                <button type="button" className="btn btn-primary landing-btn-lg" onClick={goDashboard}>
                  {signedIn ? "Open dashboard" : "Sign in to dashboard"}
                  <ArrowRight size={16} />
                </button>
                <button type="button" className="btn btn-secondary landing-btn-lg" onClick={() => scrollTo("how")}>
                  See how it works
                </button>
              </motion.div>

              <motion.ul
                className="landing-trust"
                initial={{ opacity: 0 }}
                animate={{ opacity: 1 }}
                transition={{ delay: 0.45, duration: 0.6 }}
              >
                <li>
                  <ShieldCheck size={14} /> Keys encrypted at rest
                </li>
                <li>
                  <Cpu size={14} /> Gemini · Claude · Ollama
                </li>
                <li>
                  <HardDrive size={14} /> Your own database
                </li>
              </motion.ul>
            </div>

            <div className="landing-hero-visual">
              <div className="landing-hero-glow" />
              <GlobeScene onArrive={onArrive} />

              <div className="landing-toasts" aria-live="off">
                <AnimatePresence initial={false}>
                  {toasts.map((t) => (
                    <motion.div
                      key={t.id}
                      layout
                      className="landing-toast"
                      initial={{ opacity: 0, x: 24, scale: 0.96 }}
                      animate={{ opacity: 1, x: 0, scale: 1 }}
                      exit={{ opacity: 0, x: 24, scale: 0.96 }}
                      transition={{ duration: 0.35, ease: [0.16, 1, 0.3, 1] }}
                    >
                      <span className="landing-toast-icon">
                        <MapPin size={14} />
                      </span>
                      <span className="landing-toast-text">
                        <span className="landing-toast-title">{t.business}</span>
                        <span className="landing-toast-sub">
                          {t.city} · {t.outcome}
                        </span>
                      </span>
                      <span className="landing-toast-time">now</span>
                    </motion.div>
                  ))}
                </AnimatePresence>
              </div>

              <PipelineTicker />
              <span className="landing-drag-hint">Drag to spin</span>
            </div>
          </div>
        </section>

        {/* --- Stat tiles --- */}
        <section className="landing-container landing-stats">
          {STATS.map(({ icon: Icon, tint, value, label }, i) => (
            <motion.div key={value} className="glass-card landing-stat" {...reveal} transition={{ ...reveal.transition, delay: i * 0.06 }}>
              <span className={`landing-tile-icon tint-${tint}`}>
                <Icon size={18} />
              </span>
              <span>
                <span className="landing-stat-value">{value}</span>
                <span className="landing-stat-label">{label}</span>
              </span>
            </motion.div>
          ))}
        </section>

        {/* --- Features --- */}
        <section id="features" className="landing-section">
          <div className="landing-container">
            <SectionHead
              eyebrow="Everything in one engine"
              title="From a pin on the map to a reply in your inbox"
              sub="Every step of cold outreach — finding, enriching, writing, sending and following up — lives in one app that shares the same leads."
            />
            <div className="landing-feature-grid">
              {FEATURES.map(({ icon: Icon, tint, title, body, tags }, i) => (
                <motion.article
                  key={title}
                  className="glass-card landing-feature"
                  {...reveal}
                  transition={{ ...reveal.transition, delay: (i % 3) * 0.08 }}
                >
                  <span className={`landing-tile-icon tint-${tint}`}>
                    <Icon size={18} />
                  </span>
                  <h3>{title}</h3>
                  <p>{body}</p>
                  <div className="landing-tags">
                    {tags.map((tag) => (
                      <span key={tag}>{tag}</span>
                    ))}
                  </div>
                </motion.article>
              ))}
            </div>
          </div>
        </section>

        {/* --- How it works --- */}
        <section id="how" className="landing-section landing-section-alt">
          <div className="landing-container">
            <SectionHead
              eyebrow="How it works"
              title="Four steps, one afternoon"
              sub="Start a search before lunch and have personal, verified outreach going out by the end of the day."
            />
            <div className="landing-steps">
              {STEPS.map(({ icon: Icon, title, body }, i) => (
                <motion.div
                  key={title}
                  className="landing-step"
                  {...reveal}
                  transition={{ ...reveal.transition, delay: i * 0.1 }}
                >
                  <div className="landing-step-marker">
                    <span className="landing-step-num">{String(i + 1).padStart(2, "0")}</span>
                  </div>
                  <div className="glass-card landing-step-card">
                    <span className="landing-tile-icon tint-brand">
                      <Icon size={18} />
                    </span>
                    <h3>{title}</h3>
                    <p>{body}</p>
                  </div>
                </motion.div>
              ))}
            </div>
          </div>
        </section>

        {/* --- AI tools --- */}
        <section id="tools" className="landing-section">
          <div className="landing-container">
            <SectionHead
              eyebrow="AI tools"
              title="More than a lead engine"
              sub="Five AI workspaces ride along in the same app, sharing your keys, budgets and usage tracking."
            />
            <div className="landing-tools-grid">
              {TOOLS.map(({ icon: Icon, name, body, wide, sample }, i) => (
                <motion.article
                  key={name}
                  className={`glass-card landing-tool${wide ? " is-wide" : ""}`}
                  {...reveal}
                  transition={{ ...reveal.transition, delay: i * 0.06 }}
                >
                  <div className="landing-tool-head">
                    <span className="landing-tile-icon tint-brand">
                      <Icon size={18} />
                    </span>
                    <h3>{name}</h3>
                  </div>
                  <p>{body}</p>
                  {sample && (
                    <div className="landing-rewrite">
                      <div className="landing-rewrite-row is-before">
                        <span className="landing-rewrite-tag">AI draft</span>
                        <span className="landing-rewrite-text">{sample.before}</span>
                      </div>
                      <div className="landing-rewrite-row is-after">
                        <span className="landing-rewrite-tag">Quirlbot</span>
                        <span className="landing-rewrite-text">{sample.after}</span>
                      </div>
                    </div>
                  )}
                </motion.article>
              ))}
            </div>
          </div>
        </section>

        {/* --- Security --- */}
        <section id="security" className="landing-section landing-section-alt">
          <div className="landing-container landing-security">
            <motion.div className="landing-security-copy" {...reveal}>
              <span className="landing-eyebrow">Private by design</span>
              <h2 className="landing-h2">Your pipeline, on your machine</h2>
              <p className="landing-sub">
                EluInstnt is a desktop app with its own local PostgreSQL database. API keys are encrypted before
                they're stored, and database backups never include the master key — so an exported backup is safe
                to keep anywhere.
              </p>
              <button type="button" className="btn btn-primary landing-btn-lg" onClick={goDashboard}>
                {dashboardLabel}
                <ArrowRight size={16} />
              </button>
            </motion.div>
            <motion.ul className="glass-card landing-checklist" {...reveal} transition={{ ...reveal.transition, delay: 0.1 }}>
              {SECURITY.map(({ icon: Icon, text }) => (
                <li key={text}>
                  <span className="landing-check-icon">
                    <Icon size={15} />
                  </span>
                  {text}
                  <CheckCircle2 size={15} className="landing-check-ok" />
                </li>
              ))}
            </motion.ul>
          </div>
        </section>

        {/* --- Call to action --- */}
        <section className="landing-container landing-cta-wrap">
          <motion.div className="landing-cta" {...reveal}>
            <div>
              <h2>Ready to fill your pipeline?</h2>
              <p>
                {user
                  ? `Signed in as ${user.email}. Your leads are waiting.`
                  : "Sign in and start your first search in under a minute."}
              </p>
            </div>
            <button type="button" className="btn landing-cta-btn landing-btn-lg" onClick={goDashboard}>
              {signedIn ? "Open dashboard" : "Sign in to dashboard"}
              <ArrowRight size={16} />
            </button>
          </motion.div>
        </section>

        {/* --- Footer --- */}
        <footer className="landing-footer">
          <div className="landing-container landing-footer-grid">
            <div className="landing-footer-brand">
              <Brand onClick={() => scrollTo(null)} />
              <p>Local, AI-powered lead generation and cold outreach — from a pin on the map to a reply.</p>
            </div>
            <div className="landing-footer-col">
              <span className="landing-footer-title">Product</span>
              {NAV_LINKS.map((link) => (
                <button key={link.id} type="button" onClick={() => scrollTo(link.id)}>
                  {link.label}
                </button>
              ))}
            </div>
            <div className="landing-footer-col">
              <span className="landing-footer-title">App</span>
              <Link to={signedIn ? "/leads" : "/login"}>{signedIn ? "Dashboard" : "Sign in"}</Link>
              <Link to="/pipeline/new">New pipeline</Link>
              <Link to="/settings">Settings</Link>
            </div>
            <div className="landing-footer-col">
              <span className="landing-footer-title">Developer</span>
              <a href={BOLT_FUSION_URL} target="_blank" rel="noopener noreferrer">
                Bolt Fusion Tech <ExternalLink size={12} />
              </a>
            </div>
          </div>
          <div className="landing-container landing-footer-bottom">
            <span>© {year} EluInstnt. All rights reserved.</span>
            <span>
              Developed by{" "}
              <a href={BOLT_FUSION_URL} target="_blank" rel="noopener noreferrer" className="landing-credit">
                Bolt Fusion Tech
              </a>
            </span>
          </div>
        </footer>
      </div>
    </MotionConfig>
  );
}

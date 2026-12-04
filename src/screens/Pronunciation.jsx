/**
 * EluInstnt — Pronunciation Coach
 * =================================
 * Speak a target word/phrase → the app records your voice, sends the audio to
 * Gemini (which can actually *hear* it), and an AI accent coach tells you what
 * was off and exactly how to fix it.
 *
 * Why we record raw PCM → WAV in the browser (instead of MediaRecorder/webm):
 * Gemini reliably accepts audio/wav, but browser MediaRecorder usually emits
 * webm/opus, which is finicky to hand to the model. Capturing PCM via the Web
 * Audio API and encoding a 16kHz mono 16-bit WAV ourselves avoids all codec
 * and server-side conversion headaches — it "just works" in Electron.
 */

import { useState, useEffect, useRef, useCallback } from "react";
import { motion } from "framer-motion";
import {
  Mic,
  Square,
  Volume2,
  RotateCcw,
  Sparkles,
  AlertCircle,
  Repeat,
  ArrowRight,
  TrendingUp,
  TrendingDown,
  Trophy,
} from "lucide-react";
import {
  getPronunciationStatus,
  getPronunciationWords,
  checkPronunciation,
  getPronunciationHistory,
} from "../api/client.js";
import { useNavigate } from "react-router-dom";
import ProviderKeyPanel from "../components/ProviderKeyPanel.jsx";
import { aiErrorText } from "../api/client.js";
import Segmented from "../components/Segmented.jsx";

const MAX_SECONDS = 8; // auto-stop so clips stay short and cheap
const TARGET_RATE = 16000; // 16kHz mono is plenty for speech

// --- WAV encoding helpers (pure functions, no React) ----------------------- //

function flatten(chunks, length) {
  const out = new Float32Array(length);
  let offset = 0;
  for (const c of chunks) {
    out.set(c, offset);
    offset += c.length;
  }
  return out;
}

function downsample(buffer, inRate, outRate) {
  if (outRate >= inRate) return buffer;
  const ratio = inRate / outRate;
  const newLen = Math.round(buffer.length / ratio);
  const result = new Float32Array(newLen);
  let oOff = 0;
  let iOff = 0;
  while (oOff < newLen) {
    const nextI = Math.round((oOff + 1) * ratio);
    let sum = 0;
    let count = 0;
    for (let i = iOff; i < nextI && i < buffer.length; i++) {
      sum += buffer[i];
      count += 1;
    }
    result[oOff] = count ? sum / count : 0;
    oOff += 1;
    iOff = nextI;
  }
  return result;
}

function encodeWav(samples, sampleRate) {
  const buffer = new ArrayBuffer(44 + samples.length * 2);
  const view = new DataView(buffer);
  const writeString = (off, str) => {
    for (let i = 0; i < str.length; i++) view.setUint8(off + i, str.charCodeAt(i));
  };
  writeString(0, "RIFF");
  view.setUint32(4, 36 + samples.length * 2, true);
  writeString(8, "WAVE");
  writeString(12, "fmt ");
  view.setUint32(16, 16, true);
  view.setUint16(20, 1, true); // PCM
  view.setUint16(22, 1, true); // mono
  view.setUint32(24, sampleRate, true);
  view.setUint32(28, sampleRate * 2, true);
  view.setUint16(32, 2, true);
  view.setUint16(34, 16, true);
  writeString(36, "data");
  view.setUint32(40, samples.length * 2, true);
  let off = 44;
  for (let i = 0; i < samples.length; i++, off += 2) {
    const s = Math.max(-1, Math.min(1, samples[i]));
    view.setInt16(off, s < 0 ? s * 0x8000 : s * 0x7fff, true);
  }
  return buffer;
}

function arrayBufferToBase64(ab) {
  const bytes = new Uint8Array(ab);
  let binary = "";
  const chunk = 0x8000;
  for (let i = 0; i < bytes.length; i += chunk) {
    binary += String.fromCharCode.apply(null, bytes.subarray(i, i + chunk));
  }
  return btoa(binary);
}

function speak(text, accent) {
  try {
    window.speechSynthesis.cancel();
    const u = new SpeechSynthesisUtterance(text);
    u.lang = accent === "British" ? "en-GB" : "en-US";
    u.rate = 0.85;
    window.speechSynthesis.speak(u);
  } catch {
    /* TTS not available — non-fatal */
  }
}

function scoreColor(score) {
  if (score >= 85) return "#22c55e";
  if (score >= 60) return "#eab308";
  return "#ef4444";
}

// --------------------------------------------------------------------------- //

export default function Pronunciation() {
  const [status, setStatus] = useState(null); // { ready, detail }
  const [words, setWords] = useState([]);
  const [target, setTarget] = useState("comfortable");
  const [custom, setCustom] = useState("");
  const [accent, setAccent] = useState("American");
  const [mode, setMode] = useState("free"); // "free" | "repeat"
  const [wIndex, setWIndex] = useState(0); // position in the word list (repeat mode)
  const [history, setHistory] = useState(null);

  const [recording, setRecording] = useState(false);
  const [elapsed, setElapsed] = useState(0);
  const [busy, setBusy] = useState(false);
  const [result, setResult] = useState(null);
  const [error, setError] = useState(null);

  const ctxRef = useRef(null);
  const streamRef = useRef(null);
  const procRef = useRef(null);
  const srcRef = useRef(null);
  const gainRef = useRef(null);
  const chunksRef = useRef([]);
  const lenRef = useRef(0);
  const timerRef = useRef(null);

  const loadHistory = useCallback(async () => {
    try {
      setHistory(await getPronunciationHistory());
    } catch {
      /* ignore */
    }
  }, []);

  // Re-run after a Gemini key is saved so the coach turns on without a reload.
  const loadStatus = useCallback(async () => {
    try {
      setStatus(await getPronunciationStatus());
    } catch {
      setStatus({ ready: false, unreachable: true, detail: "The backend isn't reachable." });
    }
  }, []);

  useEffect(() => {
    (async () => {
      await loadStatus();
      try {
        const w = await getPronunciationWords();
        setWords(w.words || []);
      } catch {
        /* ignore */
      }
      loadHistory();
    })();
    return () => stopTracks();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  // In "Repeat after me" mode, the coach speaks the word first so you can
  // echo it. Speak whenever the target changes while in that mode.
  useEffect(() => {
    if (mode === "repeat" && target) {
      const t = setTimeout(() => speak(target, accent), 250);
      return () => clearTimeout(t);
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [mode, target]);

  const enterRepeatMode = () => {
    setMode("repeat");
    setCustom("");
    setResult(null);
    setError(null);
    if (words.length) {
      setWIndex(0);
      setTarget(words[0].text);
    }
  };

  const nextWord = () => {
    if (!words.length) return;
    const ni = (wIndex + 1) % words.length;
    setWIndex(ni);
    setTarget(words[ni].text);
    setResult(null);
    setError(null);
  };

  const stopTracks = () => {
    try {
      if (timerRef.current) clearInterval(timerRef.current);
      procRef.current?.disconnect();
      gainRef.current?.disconnect();
      srcRef.current?.disconnect();
      streamRef.current?.getTracks().forEach((t) => t.stop());
      if (ctxRef.current && ctxRef.current.state !== "closed") ctxRef.current.close();
    } catch {
      /* ignore cleanup errors */
    }
    procRef.current = null;
    gainRef.current = null;
    srcRef.current = null;
    streamRef.current = null;
    ctxRef.current = null;
  };

  const startRecording = async () => {
    setError(null);
    setResult(null);
    try {
      const stream = await navigator.mediaDevices.getUserMedia({
        audio: {
          channelCount: 1,
          echoCancellation: true,
          noiseSuppression: true,
          autoGainControl: true,
        },
      });
      const Ctx = window.AudioContext || window.webkitAudioContext;
      const ctx = new Ctx();
      const source = ctx.createMediaStreamSource(stream);
      const processor = ctx.createScriptProcessor(4096, 1, 1);
      const gain = ctx.createGain();
      gain.gain.value = 0; // mute the passthrough so we don't echo to speakers

      chunksRef.current = [];
      lenRef.current = 0;
      processor.onaudioprocess = (e) => {
        const data = e.inputBuffer.getChannelData(0);
        chunksRef.current.push(new Float32Array(data));
        lenRef.current += data.length;
      };
      source.connect(processor);
      processor.connect(gain);
      gain.connect(ctx.destination);

      ctxRef.current = ctx;
      streamRef.current = stream;
      srcRef.current = source;
      procRef.current = processor;
      gainRef.current = gain;

      setRecording(true);
      setElapsed(0);
      timerRef.current = setInterval(() => {
        setElapsed((s) => {
          const next = s + 1;
          if (next >= MAX_SECONDS) stopAndSend();
          return next;
        });
      }, 1000);
    } catch (e) {
      setError(
        e?.name === "NotAllowedError"
          ? "Microphone permission was denied. Allow mic access and try again."
          : "Could not start the microphone. Is another app using it?",
      );
    }
  };

  const stopAndSend = useCallback(async () => {
    if (!ctxRef.current) return;
    const inRate = ctxRef.current.sampleRate;
    const flat = flatten(chunksRef.current, lenRef.current);
    stopTracks();
    setRecording(false);

    if (!flat.length) {
      setError("No audio captured — try again.");
      return;
    }
    const down = downsample(flat, inRate, TARGET_RATE);
    const wav = encodeWav(down, TARGET_RATE);
    const b64 = arrayBufferToBase64(wav);

    const phrase = (custom.trim() || target).trim();
    setBusy(true);
    setError(null);
    try {
      const res = await checkPronunciation({
        target: phrase,
        audioBase64: b64,
        mimeType: "audio/wav",
        accent,
      });
      setResult(res);
      loadHistory();
    } catch (e) {
      const d = e?.response?.data || {};
      setError({
        text: aiErrorText(e, "Could not analyze that clip. Try again."),
        code: d.code,
        retryAfter: d.retry_after,
      });
    }
    setBusy(false);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [custom, target, accent]);

  const activeTarget = (custom.trim() || target).trim();
  const notReady = Boolean(status && !status.ready);
  const canRecord = !busy && Boolean(activeTarget) && !notReady;

  return (
    <motion.div
      initial={{ opacity: 0, y: 8 }}
      animate={{ opacity: 1, y: 0 }}
      style={{ height: "100%", overflow: "auto", padding: "24px", display: "flex", flexDirection: "column", gap: "16px" }}
    >
      {/* Header */}
      <div style={{ display: "flex", alignItems: "flex-end", justifyContent: "space-between", gap: "16px", flexWrap: "wrap" }}>
        <div>
          <h1
            style={{
              fontSize: "22px",
              fontWeight: 700,
              color: "var(--color-text-primary)",
              display: "flex",
              alignItems: "center",
              gap: "10px",
              letterSpacing: "-0.3px",
            }}
          >
            <Mic size={20} color="var(--color-brand-500)" />
            Pronunciation Coach
          </h1>
          <p style={{ fontSize: "13px", color: "var(--color-text-tertiary)", marginTop: "2px" }}>
            Pick a word, hear it, then say it. Your AI coach scores you and shows how to fix each sound.
          </p>
        </div>
        <Segmented
          ariaLabel="Accent"
          value={accent}
          onChange={setAccent}
          options={["American", "British"].map((a) => ({ value: a, label: a }))}
        />
      </div>

      {/* Not ready: set the Gemini key right here instead of hunting in Settings. */}
      {notReady && (
        <div
          className="glass-card"
          style={{
            display: "flex",
            gap: "12px",
            borderColor: "rgba(245, 158, 11, 0.35)",
            background: "rgba(245, 158, 11, 0.06)",
          }}
        >
          <AlertCircle size={18} color="var(--color-accent-amber)" style={{ flexShrink: 0, marginTop: "2px" }} />
          <div style={{ flex: 1, minWidth: 0 }}>
            {status.unreachable ? (
              <div style={{ fontSize: "13px", color: "var(--color-text-secondary)" }}>{status.detail}</div>
            ) : status.code && status.code !== "missing_key" ? (
              <>
                <div style={{ fontSize: "14px", fontWeight: 600, color: "var(--color-text-primary)" }}>
                  The coach can&apos;t run with the current setup
                </div>
                <div style={{ fontSize: "13px", color: "var(--color-text-secondary)", marginTop: "4px", lineHeight: 1.55 }}>
                  {status.detail}
                </div>
                <SettingsLink />
              </>
            ) : (
              <>
                <div style={{ fontSize: "14px", fontWeight: 600, color: "var(--color-text-primary)" }}>
                  Add a Google Gemini key to turn on voice coaching
                </div>
                <div style={{ fontSize: "13px", color: "var(--color-text-secondary)", marginTop: "4px", lineHeight: 1.55, maxWidth: "90ch" }}>
                  The coach has to <em>hear</em> your recording, and Gemini is the model that listens. Get a free key
                  at <strong>aistudio.google.com/apikey</strong> and paste it below. It's stored encrypted and used
                  app-wide.
                </div>
                <ProviderKeyPanel provider="gemini" onSaved={loadStatus} />
              </>
            )}
          </div>
        </div>
      )}

      <div className="pron-grid">
        {/* Practice: target word, record button and word picker in one card */}
        <div className="glass-card" style={{ display: "flex", flexDirection: "column", gap: "20px", minWidth: 0 }}>
          <Segmented
            fill
            ariaLabel="Practice mode"
            value={mode}
            onChange={(m) => (m === "repeat" ? enterRepeatMode() : setMode("free"))}
            options={[
              { value: "free", label: "Free practice", icon: Mic },
              { value: "repeat", label: "Repeat after me", icon: Repeat },
            ]}
          />

          <div style={{ display: "flex", alignItems: "center", gap: "24px", flexWrap: "wrap" }}>
            <div style={{ flex: 1, minWidth: "240px" }}>
              <div style={{ fontSize: "11px", textTransform: "uppercase", letterSpacing: "0.06em", color: "var(--color-text-tertiary)", fontWeight: 600 }}>
                Say this {accent} English {activeTarget.includes(" ") ? "phrase" : "word"}
              </div>
              <div
                style={{
                  fontSize: activeTarget.length > 28 ? "24px" : "36px",
                  fontWeight: 700,
                  color: "var(--color-text-primary)",
                  lineHeight: 1.2,
                  marginTop: "6px",
                  overflowWrap: "anywhere",
                  letterSpacing: "-0.5px",
                }}
              >
                {activeTarget || "—"}
              </div>
              <button
                className="btn btn-secondary"
                onClick={() => speak(activeTarget, accent)}
                disabled={!activeTarget}
                style={{ marginTop: "14px" }}
              >
                <Volume2 size={15} /> Hear it
              </button>
              {mode === "repeat" && words.length > 0 && (
                <div style={{ marginTop: "12px", fontSize: "12.5px", color: "var(--color-text-tertiary)", lineHeight: 1.5 }}>
                  Word {wIndex + 1} of {words.length} · I'll say it, then you repeat it.
                  {words[wIndex]?.hint && <span> Hint: {words[wIndex].hint}</span>}
                </div>
              )}
            </div>

            {/* Record control */}
            <div style={{ display: "flex", flexDirection: "column", alignItems: "center", gap: "10px", minWidth: "150px" }}>
              <button
                onClick={recording ? stopAndSend : startRecording}
                disabled={!recording && !canRecord}
                aria-label={recording ? "Stop recording" : "Start recording"}
                className={recording ? "pron-recording" : undefined}
                style={{
                  width: "96px",
                  height: "96px",
                  borderRadius: "50%",
                  border: "none",
                  cursor: recording || canRecord ? "pointer" : "not-allowed",
                  color: "#fff",
                  background: recording ? "var(--color-accent-red)" : "var(--color-brand-500)",
                  boxShadow: recording ? undefined : "0 8px 24px rgba(109, 40, 217, 0.35)",
                  display: "flex",
                  alignItems: "center",
                  justifyContent: "center",
                  transition: "background 0.15s, opacity 0.15s",
                  opacity: recording || canRecord ? 1 : 0.45,
                }}
              >
                {recording ? <Square size={30} fill="#fff" /> : <Mic size={36} />}
              </button>
              <div style={{ fontSize: "12.5px", color: "var(--color-text-tertiary)", textAlign: "center", minHeight: "18px" }}>
                {busy
                  ? "Analyzing your pronunciation…"
                  : recording
                    ? `Listening… ${elapsed}s · tap to stop`
                    : notReady
                      ? "Needs a Gemini key"
                      : `Tap to record · up to ${MAX_SECONDS}s`}
              </div>
            </div>
          </div>

          {/* Free mode: your own text or a starter word */}
          {mode === "free" && (
            <div style={{ borderTop: "1px solid var(--color-surface-300)", paddingTop: "18px", display: "flex", flexDirection: "column", gap: "12px" }}>
              <input
                className="input"
                placeholder="Type your own word or sentence to practice…"
                value={custom}
                onChange={(e) => setCustom(e.target.value)}
              />
              <div>
                <div style={{ fontSize: "11px", textTransform: "uppercase", letterSpacing: "0.06em", color: "var(--color-text-tertiary)", fontWeight: 600 }}>
                  Or pick one
                </div>
                <div style={{ display: "flex", flexWrap: "wrap", gap: "6px", marginTop: "8px" }}>
                  {words.map((w) => {
                    const active = !custom.trim() && target === w.text;
                    return (
                      <button
                        key={w.text}
                        onClick={() => {
                          setCustom("");
                          setTarget(w.text);
                          setResult(null);
                        }}
                        title={w.hint}
                        style={{
                          fontSize: "12.5px",
                          padding: "5px 12px",
                          borderRadius: "999px",
                          cursor: "pointer",
                          fontFamily: "var(--font-sans)",
                          border: `1px solid ${active ? "var(--color-brand-500)" : "var(--color-surface-300)"}`,
                          background: active ? "rgba(109, 40, 217, 0.12)" : "var(--color-surface-150)",
                          color: active ? "var(--color-brand-300)" : "var(--color-text-secondary)",
                          fontWeight: active ? 600 : 400,
                        }}
                      >
                        {w.text}
                      </button>
                    );
                  })}
                </div>
              </div>
            </div>
          )}

          {error && <CoachError error={error} />}
        </div>

        {/* Feedback + progress */}
        <div style={{ display: "flex", flexDirection: "column", gap: "16px", minWidth: 0 }}>
          {result ? (
            <>
              <FeedbackCard result={result} accent={accent} onRetry={startRecording} />
              {mode === "repeat" && (
                <button className="btn btn-primary" onClick={nextWord} style={{ justifyContent: "center", padding: "10px" }}>
                  Next word <ArrowRight size={16} />
                </button>
              )}
            </>
          ) : (
            <FeedbackPlaceholder busy={busy} />
          )}
          <ProgressPanel history={history} />
        </div>
      </div>
    </motion.div>
  );
}

const sectionTitle = {
  fontSize: "14px",
  fontWeight: 600,
  color: "var(--color-text-primary)",
  display: "flex",
  alignItems: "center",
  gap: "8px",
};

// Shown in the feedback column until the first recording is scored.
function FeedbackPlaceholder({ busy }) {
  const steps = [
    "Pick a word, or type your own word or sentence.",
    "Press Hear it to listen to how it should sound.",
    `Tap the microphone and say it (up to ${MAX_SECONDS} seconds).`,
    "Get a score out of 100, what the coach heard, and how to fix each sound.",
  ];
  return (
    <div className="glass-card" style={{ display: "flex", flexDirection: "column", gap: "14px" }}>
      <div style={sectionTitle}>
        <Sparkles size={15} color="var(--color-brand-500)" /> Your feedback
      </div>
      {busy ? (
        <div style={{ fontSize: "13px", color: "var(--color-text-tertiary)" }}>Analyzing your pronunciation…</div>
      ) : (
        <ol style={{ listStyle: "none", display: "flex", flexDirection: "column", gap: "10px" }}>
          {steps.map((text, i) => (
            <li key={i} style={{ display: "flex", gap: "10px", alignItems: "flex-start", fontSize: "13px", color: "var(--color-text-secondary)", lineHeight: 1.5 }}>
              <span
                style={{
                  width: "22px",
                  height: "22px",
                  flexShrink: 0,
                  borderRadius: "50%",
                  display: "grid",
                  placeItems: "center",
                  fontSize: "11.5px",
                  fontWeight: 700,
                  background: "rgba(109, 40, 217, 0.12)",
                  color: "var(--color-brand-300)",
                }}
              >
                {i + 1}
              </span>
              {text}
            </li>
          ))}
        </ol>
      )}
    </div>
  );
}

function ProgressStat({ label, value, color }) {
  return (
    <div
      style={{
        padding: "10px 8px",
        borderRadius: "var(--radius-md)",
        background: "var(--color-surface-200)",
        textAlign: "center",
      }}
    >
      <div style={{ fontSize: "20px", fontWeight: 700, color: color || "var(--color-text-primary)", display: "flex", alignItems: "center", justifyContent: "center", gap: "2px" }}>
        {value}
      </div>
      <div style={{ fontSize: "10.5px", textTransform: "uppercase", letterSpacing: "0.05em", color: "var(--color-text-tertiary)", marginTop: "2px" }}>
        {label}
      </div>
    </div>
  );
}

function ProgressPanel({ history }) {
  const stats = history?.stats;
  if (!stats || stats.total === 0) {
    return (
      <div className="glass-card" style={{ display: "flex", flexDirection: "column", gap: "8px" }}>
        <div style={sectionTitle}>
          <Trophy size={15} color="var(--color-brand-500)" /> Your progress
        </div>
        <div style={{ fontSize: "13px", color: "var(--color-text-tertiary)", lineHeight: 1.5 }}>
          Your scores, best words and trend show up here after your first recording.
        </div>
      </div>
    );
  }
  const { recent = [], per_word = [] } = history;
  const trendColor =
    stats.trend > 0 ? "var(--color-accent-green)" : stats.trend < 0 ? "var(--color-accent-red)" : "var(--color-text-muted)";

  return (
    <div className="glass-card" style={{ display: "flex", flexDirection: "column", gap: "14px" }}>
      <div style={sectionTitle}>
        <Trophy size={15} color="var(--color-brand-500)" /> Your progress
      </div>

      <div style={{ display: "grid", gridTemplateColumns: "repeat(5, minmax(0, 1fr))", gap: "8px" }}>
        <ProgressStat label="Avg" value={stats.avg_score} color={scoreColor(stats.avg_score)} />
        <ProgressStat label="Best" value={stats.best_score} color={scoreColor(stats.best_score)} />
        <ProgressStat label="Today" value={stats.today} />
        <ProgressStat label="Total" value={stats.total} />
        <ProgressStat
          label="Trend"
          color={trendColor}
          value={
            <>
              {stats.trend > 0 ? <TrendingUp size={16} /> : stats.trend < 0 ? <TrendingDown size={16} /> : null}
              {stats.trend > 0 ? `+${stats.trend}` : stats.trend}
            </>
          }
        />
      </div>

      {/* Recent attempts as a small score strip (oldest → newest) */}
      {recent.length > 0 && (
        <div>
          <div style={{ fontSize: "11px", textTransform: "uppercase", letterSpacing: "0.05em", color: "var(--color-text-tertiary)", marginBottom: "6px" }}>
            Recent attempts
          </div>
          <div style={{ display: "flex", gap: "3px", alignItems: "flex-end", height: "44px" }}>
            {[...recent].reverse().map((r) => (
              <div
                key={r.id}
                title={`${r.target}: ${r.score}`}
                style={{
                  flex: 1,
                  maxWidth: "24px",
                  height: `${Math.max(6, r.score)}%`,
                  background: scoreColor(r.score),
                  borderRadius: "4px 4px 0 0",
                  minWidth: "3px",
                }}
              />
            ))}
          </div>
        </div>
      )}

      {/* Best score per word */}
      {per_word.length > 0 && (
        <div style={{ display: "flex", flexDirection: "column", gap: "6px" }}>
          <div style={{ fontSize: "11px", textTransform: "uppercase", letterSpacing: "0.05em", color: "var(--color-text-tertiary)" }}>
            Best per word
          </div>
          {per_word.map((w) => (
            <div key={w.target} style={{ display: "flex", alignItems: "center", justifyContent: "space-between", gap: "12px", fontSize: "13px" }}>
              <span style={{ color: "var(--color-text-secondary)", overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap" }}>
                {w.target}
              </span>
              <span style={{ display: "flex", alignItems: "center", gap: "10px", flexShrink: 0 }}>
                <span style={{ color: "var(--color-text-muted)", fontSize: "11.5px" }}>×{w.attempts}</span>
                <span style={{ fontWeight: 700, color: scoreColor(w.best), minWidth: "26px", textAlign: "right" }}>{w.best}</span>
              </span>
            </div>
          ))}
        </div>
      )}
    </div>
  );
}

// Codes the learner fixes in Settings (key, model choice, quota) — not by retrying.
const SETTINGS_CODES = new Set([
  "missing_key", "auth_failed", "permission_denied", "model_unavailable", "not_configured",
  "unsupported_capability", "billing_required", "quota_exhausted",
]);

function SettingsLink() {
  const navigate = useNavigate();
  return (
    <button
      type="button"
      className="btn btn-secondary"
      style={{ marginTop: "8px" }}
      onClick={() => navigate("/settings#ai-modules")}
    >
      Open AI settings
    </button>
  );
}

function CoachError({ error }) {
  const text = typeof error === "string" ? error : error.text;
  const code = typeof error === "string" ? null : error.code;
  const wait = typeof error === "string" ? null : error.retryAfter;
  return (
    <div
      role="alert"
      style={{
        display: "flex",
        gap: "8px",
        alignItems: "flex-start",
        padding: "10px 12px",
        borderRadius: "var(--radius-md)",
        border: "1px solid color-mix(in srgb, var(--color-accent-red) 35%, transparent)",
        background: "color-mix(in srgb, var(--color-accent-red) 8%, transparent)",
        fontSize: "13px",
        color: "var(--color-text-secondary)",
      }}
    >
      <AlertCircle size={15} color="var(--color-accent-red)" style={{ flexShrink: 0, marginTop: "1px" }} />
      <div style={{ flex: 1, minWidth: 0 }}>
        {text}
        {code === "rate_limited" && wait ? ` (about ${Math.ceil(wait)}s)` : ""}
        {SETTINGS_CODES.has(code) && <div><SettingsLink /></div>}
      </div>
    </div>
  );
}

function FeedbackCard({ result, accent, onRetry }) {
  const color = scoreColor(result.score);
  return (
    <motion.div
      initial={{ opacity: 0, y: 8 }}
      animate={{ opacity: 1, y: 0 }}
      className="glass-card"
      style={{ borderTop: `3px solid ${color}`, display: "flex", flexDirection: "column", gap: "14px" }}
    >
      <div style={{ display: "flex", alignItems: "center", gap: "16px", flexWrap: "wrap" }}>
        <div style={{ textAlign: "center", minWidth: "84px" }}>
          <div style={{ fontSize: "36px", fontWeight: 800, color, lineHeight: 1 }}>{result.score}</div>
          <div style={{ fontSize: "10.5px", textTransform: "uppercase", letterSpacing: "0.06em", color: "var(--color-text-tertiary)", marginTop: "2px" }}>
            / 100
          </div>
        </div>
        <div style={{ flex: 1, minWidth: "180px" }}>
          <div style={{ fontSize: "17px", fontWeight: 700, color: "var(--color-text-primary)" }}>
            {result.is_correct ? "✓ " : ""}
            {result.verdict || (result.is_correct ? "Nicely done!" : "Keep practicing")}
          </div>
          <div style={{ fontSize: "13px", color: "var(--color-text-secondary)", marginTop: "4px" }}>
            You said: <strong>{result.heard || "—"}</strong>
            {Number.isInteger(result.syllables_heard) && result.syllables_heard > 0 && (
              <span style={{ color: "var(--color-text-tertiary)" }}> · {result.syllables_heard} syllable{result.syllables_heard === 1 ? "" : "s"}</span>
            )}
          </div>
          {result.stress && (
            <div style={{ fontSize: "12.5px", color: "var(--color-text-tertiary)" }}>Stress: {result.stress}</div>
          )}
          {result.correct_phonetic && (
            <div style={{ fontSize: "13px", color: "var(--color-text-secondary)", display: "flex", alignItems: "center", gap: "6px" }}>
              Target: <strong>{result.correct_phonetic}</strong>
              {result.ipa && <span style={{ color: "var(--color-text-tertiary)" }}>{result.ipa}</span>}
              <button
                className="btn btn-ghost"
                onClick={() => speak(result.target, accent)}
                aria-label="Hear the target again"
                title="Hear it again"
                style={{ fontSize: "11px", padding: "2px 8px" }}
              >
                <Volume2 size={13} />
              </button>
            </div>
          )}
        </div>
      </div>

      {/* Errors with fixes */}
      {result.errors?.length > 0 && (
        <div style={{ display: "flex", flexDirection: "column", gap: "8px" }}>
          {result.errors.map((er, i) => (
            <div
              key={i}
              style={{
                padding: "10px 12px",
                borderRadius: "var(--radius-md)",
                background: "var(--color-surface-200)",
                border: "1px solid var(--color-surface-300)",
              }}
            >
              <div style={{ fontSize: "13px", fontWeight: 600, color: "var(--color-text-primary)" }}>
                “{er.sound}” — {er.problem}
              </div>
              <div style={{ fontSize: "13px", color: "var(--color-text-secondary)", marginTop: "3px" }}>💡 {er.fix}</div>
            </div>
          ))}
        </div>
      )}

      {result.tip && (
        <div style={{ fontSize: "13px", color: "var(--color-text-secondary)", fontStyle: "italic" }}>{result.tip}</div>
      )}
      {result.accent_note && (
        <div style={{ fontSize: "12.5px", color: "var(--color-text-tertiary)" }}>US vs UK: {result.accent_note}</div>
      )}

      <div>
        <button className="btn btn-secondary" onClick={onRetry}>
          <RotateCcw size={15} /> Try again
        </button>
      </div>
    </motion.div>
  );
}

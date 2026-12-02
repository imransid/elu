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

  useEffect(() => {
    (async () => {
      try {
        setStatus(await getPronunciationStatus());
      } catch {
        setStatus({ ready: false, detail: "Backend not reachable." });
      }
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
      setError(e?.response?.data?.detail || "Could not analyze that clip. Try again.");
    }
    setBusy(false);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [custom, target, accent]);

  const activeTarget = (custom.trim() || target).trim();

  return (
    <motion.div
      initial={{ opacity: 0, y: 8 }}
      animate={{ opacity: 1, y: 0 }}
      style={{ padding: "28px", maxWidth: "760px", margin: "0 auto" }}
    >
      {/* Header */}
      <div
        style={{
          display: "flex",
          alignItems: "center",
          justifyContent: "space-between",
          marginBottom: "18px",
          flexWrap: "wrap",
          gap: "12px",
        }}
      >
        <div>
          <h1
            style={{
              fontSize: "22px",
              fontWeight: 700,
              color: "var(--color-text-primary)",
              display: "flex",
              alignItems: "center",
              gap: "10px",
            }}
          >
            <Sparkles size={20} color="var(--color-brand-500, #a855f7)" />
            Pronunciation Coach
          </h1>
          <p style={{ fontSize: "13px", color: "var(--color-text-muted)", marginTop: "4px" }}>
            Pick a word, hear it, then say it. Your AI coach tells you exactly how to fix it.
          </p>
        </div>

        {/* Accent toggle */}
        <div style={{ display: "flex", gap: "6px" }}>
          {["American", "British"].map((a) => (
            <button
              key={a}
              className="btn"
              onClick={() => setAccent(a)}
              style={{
                fontSize: "12px",
                padding: "6px 12px",
                background:
                  accent === a ? "var(--color-brand-500, #a855f7)" : "transparent",
                color: accent === a ? "#fff" : "var(--color-text-secondary)",
                border: "1px solid var(--color-surface-300)",
              }}
            >
              {a}
            </button>
          ))}
        </div>
      </div>

      {/* Mode switch */}
      <div style={{ display: "flex", gap: "6px", marginBottom: "16px" }}>
        <button
          className="btn"
          onClick={() => setMode("free")}
          style={{
            flex: 1,
            fontSize: "13px",
            padding: "8px",
            display: "flex",
            alignItems: "center",
            justifyContent: "center",
            gap: "6px",
            background: mode === "free" ? "var(--color-brand-500, #a855f7)" : "transparent",
            color: mode === "free" ? "#fff" : "var(--color-text-secondary)",
            border: "1px solid var(--color-surface-300)",
          }}
        >
          <Mic size={15} /> Free practice
        </button>
        <button
          className="btn"
          onClick={enterRepeatMode}
          style={{
            flex: 1,
            fontSize: "13px",
            padding: "8px",
            display: "flex",
            alignItems: "center",
            justifyContent: "center",
            gap: "6px",
            background: mode === "repeat" ? "var(--color-brand-500, #a855f7)" : "transparent",
            color: mode === "repeat" ? "#fff" : "var(--color-text-secondary)",
            border: "1px solid var(--color-surface-300)",
          }}
        >
          <Repeat size={15} /> Repeat after me
        </button>
      </div>

      {/* Not-ready banner */}
      {status && !status.ready && (
        <div
          className="glass-card"
          style={{
            borderLeft: "3px solid #eab308",
            background: "rgba(234,179,8,0.08)",
            marginBottom: "16px",
            display: "flex",
            gap: "10px",
            alignItems: "flex-start",
          }}
        >
          <AlertCircle size={18} color="#eab308" style={{ marginTop: "1px" }} />
          <div style={{ fontSize: "13px", color: "var(--color-text-secondary)" }}>
            {status.detail} The coach needs to <em>hear</em> your voice, which uses
            Google Gemini. Add a Gemini API key in <strong>Settings</strong> to enable it.
          </div>
        </div>
      )}

      {/* Target card */}
      <div className="glass-card" style={{ marginBottom: "16px" }}>
        <div style={{ fontSize: "11px", textTransform: "uppercase", letterSpacing: "0.05em", color: "var(--color-text-muted)", marginBottom: "6px" }}>
          Say this {accent} English {activeTarget.includes(" ") ? "phrase" : "word"}
        </div>
        <div style={{ display: "flex", alignItems: "center", gap: "12px", flexWrap: "wrap" }}>
          <div style={{ fontSize: "26px", fontWeight: 700, color: "var(--color-text-primary)" }}>
            {activeTarget || "—"}
          </div>
          <button
            className="btn btn-ghost"
            onClick={() => speak(activeTarget, accent)}
            disabled={!activeTarget}
            style={{ display: "flex", alignItems: "center", gap: "6px", fontSize: "13px" }}
          >
            <Volume2 size={16} /> Hear it
          </button>
        </div>

        {/* Free mode: custom phrase + starter chips */}
        {mode === "free" && (
          <>
            <input
              className="input"
              style={{ marginTop: "12px" }}
              placeholder="…or type your own word / sentence to practice"
              value={custom}
              onChange={(e) => setCustom(e.target.value)}
            />

            <div style={{ display: "flex", flexWrap: "wrap", gap: "6px", marginTop: "12px" }}>
              {words.map((w) => (
                <button
                  key={w.text}
                  onClick={() => {
                    setCustom("");
                    setTarget(w.text);
                    setResult(null);
                  }}
                  title={w.hint}
                  style={{
                    fontSize: "12px",
                    padding: "5px 10px",
                    borderRadius: "999px",
                    cursor: "pointer",
                    border: "1px solid var(--color-surface-300)",
                    background:
                      !custom.trim() && target === w.text
                        ? "rgba(168,85,247,0.15)"
                        : "transparent",
                    color:
                      !custom.trim() && target === w.text
                        ? "var(--color-brand-500, #a855f7)"
                        : "var(--color-text-secondary)",
                  }}
                >
                  {w.text}
                </button>
              ))}
            </div>
          </>
        )}

        {/* Repeat mode: progress through the list */}
        {mode === "repeat" && words.length > 0 && (
          <div style={{ marginTop: "12px", fontSize: "12px", color: "var(--color-text-muted)" }}>
            Word {wIndex + 1} of {words.length} · I'll say it, then you repeat it.
            {words[wIndex]?.hint && (
              <span> Hint: {words[wIndex].hint}</span>
            )}
          </div>
        )}
      </div>

      {/* Record control */}
      <div style={{ display: "flex", flexDirection: "column", alignItems: "center", gap: "10px", margin: "10px 0 18px" }}>
        <button
          onClick={recording ? stopAndSend : startRecording}
          disabled={busy || !activeTarget || (status && !status.ready)}
          style={{
            width: "92px",
            height: "92px",
            borderRadius: "50%",
            border: "none",
            cursor: busy ? "default" : "pointer",
            color: "#fff",
            background: recording
              ? "#ef4444"
              : "var(--color-brand-500, #a855f7)",
            boxShadow: recording
              ? "0 0 0 8px rgba(239,68,68,0.18)"
              : "0 6px 20px rgba(168,85,247,0.35)",
            display: "flex",
            alignItems: "center",
            justifyContent: "center",
            transition: "all 0.15s",
            opacity: busy || !activeTarget || (status && !status.ready) ? 0.5 : 1,
          }}
        >
          {recording ? <Square size={30} fill="#fff" /> : <Mic size={34} />}
        </button>
        <div style={{ fontSize: "13px", color: "var(--color-text-muted)", minHeight: "18px" }}>
          {busy
            ? "Analyzing your pronunciation…"
            : recording
            ? `Listening… ${elapsed}s (tap to stop)`
            : "Tap to record"}
        </div>
      </div>

      {error && (
        <div
          className="glass-card"
          style={{ borderLeft: "3px solid #ef4444", background: "rgba(239,68,68,0.08)", marginBottom: "16px", fontSize: "13px", color: "var(--color-text-secondary)" }}
        >
          {error}
        </div>
      )}

      {/* Feedback */}
      {result && <FeedbackCard result={result} accent={accent} onRetry={startRecording} />}

      {/* Repeat mode: advance to the next word */}
      {mode === "repeat" && result && (
        <button
          className="btn"
          onClick={nextWord}
          style={{
            marginTop: "12px",
            width: "100%",
            display: "flex",
            alignItems: "center",
            justifyContent: "center",
            gap: "8px",
            fontSize: "14px",
            padding: "10px",
            background: "var(--color-brand-500, #a855f7)",
            color: "#fff",
            border: "none",
          }}
        >
          Next word <ArrowRight size={16} />
        </button>
      )}

      {/* Progress */}
      <ProgressPanel history={history} />
    </motion.div>
  );
}

function ProgressPanel({ history }) {
  if (!history || !history.stats || history.stats.total === 0) return null;
  const { stats, recent = [], per_word = [] } = history;

  const Stat = ({ label, value, color }) => (
    <div style={{ textAlign: "center", flex: 1 }}>
      <div style={{ fontSize: "22px", fontWeight: 800, color: color || "var(--color-text-primary)" }}>
        {value}
      </div>
      <div style={{ fontSize: "10px", textTransform: "uppercase", letterSpacing: "0.05em", color: "var(--color-text-muted)" }}>
        {label}
      </div>
    </div>
  );

  return (
    <div className="glass-card" style={{ marginTop: "20px" }}>
      <div style={{ fontSize: "13px", fontWeight: 700, color: "var(--color-text-primary)", marginBottom: "12px", display: "flex", alignItems: "center", gap: "6px" }}>
        <Trophy size={15} color="var(--color-brand-500, #a855f7)" /> Your progress
      </div>

      <div style={{ display: "flex", gap: "10px", marginBottom: "8px" }}>
        <Stat label="Avg score" value={stats.avg_score} color={scoreColor(stats.avg_score)} />
        <Stat label="Best" value={stats.best_score} color={scoreColor(stats.best_score)} />
        <Stat label="Today" value={stats.today} />
        <Stat label="Total" value={stats.total} />
        <div style={{ textAlign: "center", flex: 1 }}>
          <div
            style={{
              fontSize: "22px",
              fontWeight: 800,
              color: stats.trend > 0 ? "#22c55e" : stats.trend < 0 ? "#ef4444" : "var(--color-text-muted)",
              display: "flex",
              alignItems: "center",
              justifyContent: "center",
              gap: "2px",
            }}
          >
            {stats.trend > 0 ? <TrendingUp size={18} /> : stats.trend < 0 ? <TrendingDown size={18} /> : null}
            {stats.trend > 0 ? `+${stats.trend}` : stats.trend}
          </div>
          <div style={{ fontSize: "10px", textTransform: "uppercase", letterSpacing: "0.05em", color: "var(--color-text-muted)" }}>
            Trend
          </div>
        </div>
      </div>

      {/* Recent attempts as a tiny score strip */}
      {recent.length > 0 && (
        <div style={{ display: "flex", gap: "3px", alignItems: "flex-end", height: "40px", marginTop: "10px" }}>
          {[...recent].reverse().map((r) => (
            <div
              key={r.id}
              title={`${r.target}: ${r.score}`}
              style={{
                flex: 1,
                height: `${Math.max(6, r.score)}%`,
                background: scoreColor(r.score),
                borderRadius: "2px",
                minWidth: "3px",
                opacity: 0.85,
              }}
            />
          ))}
        </div>
      )}

      {/* Per-word best */}
      {per_word.length > 0 && (
        <div style={{ marginTop: "14px", display: "flex", flexDirection: "column", gap: "5px" }}>
          {per_word.map((w) => (
            <div
              key={w.target}
              style={{ display: "flex", alignItems: "center", justifyContent: "space-between", fontSize: "12px" }}
            >
              <span style={{ color: "var(--color-text-secondary)", overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap", maxWidth: "70%" }}>
                {w.target}
              </span>
              <span style={{ display: "flex", alignItems: "center", gap: "8px" }}>
                <span style={{ color: "var(--color-text-muted)", fontSize: "11px" }}>×{w.attempts}</span>
                <span style={{ fontWeight: 700, color: scoreColor(w.best), minWidth: "26px", textAlign: "right" }}>
                  {w.best}
                </span>
              </span>
            </div>
          ))}
        </div>
      )}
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
      style={{ borderTop: `3px solid ${color}` }}
    >
      <div style={{ display: "flex", alignItems: "center", gap: "16px", flexWrap: "wrap" }}>
        {/* Score */}
        <div style={{ textAlign: "center", minWidth: "84px" }}>
          <div style={{ fontSize: "34px", fontWeight: 800, color, lineHeight: 1 }}>
            {result.score}
          </div>
          <div style={{ fontSize: "10px", textTransform: "uppercase", letterSpacing: "0.06em", color: "var(--color-text-muted)" }}>
            / 100
          </div>
        </div>
        <div style={{ flex: 1, minWidth: "200px" }}>
          <div style={{ fontSize: "17px", fontWeight: 700, color: "var(--color-text-primary)" }}>
            {result.is_correct ? "✓ " : ""}
            {result.verdict || (result.is_correct ? "Nicely done!" : "Keep practicing")}
          </div>
          <div style={{ fontSize: "13px", color: "var(--color-text-secondary)", marginTop: "4px" }}>
            You said: <strong>{result.heard || "—"}</strong>
          </div>
          {result.correct_phonetic && (
            <div style={{ fontSize: "13px", color: "var(--color-text-secondary)", display: "flex", alignItems: "center", gap: "6px" }}>
              Target: <strong>{result.correct_phonetic}</strong>
              <button
                className="btn btn-ghost"
                onClick={() => speak(result.target, accent)}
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
        <div style={{ marginTop: "14px", display: "flex", flexDirection: "column", gap: "8px" }}>
          {result.errors.map((er, i) => (
            <div
              key={i}
              style={{
                padding: "10px 12px",
                borderRadius: "var(--radius-md)",
                background: "var(--color-surface-200, rgba(255,255,255,0.03))",
                border: "1px solid var(--color-surface-300)",
              }}
            >
              <div style={{ fontSize: "13px", fontWeight: 600, color: "var(--color-text-primary)" }}>
                “{er.sound}” — {er.problem}
              </div>
              <div style={{ fontSize: "13px", color: "var(--color-text-secondary)", marginTop: "3px" }}>
                💡 {er.fix}
              </div>
            </div>
          ))}
        </div>
      )}

      {result.tip && (
        <div style={{ marginTop: "12px", fontSize: "13px", color: "var(--color-text-secondary)", fontStyle: "italic" }}>
          {result.tip}
        </div>
      )}

      <button
        className="btn"
        onClick={onRetry}
        style={{ marginTop: "14px", display: "flex", alignItems: "center", gap: "6px", fontSize: "13px" }}
      >
        <RotateCcw size={15} /> Try again
      </button>
    </motion.div>
  );
}

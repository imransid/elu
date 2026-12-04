/**
 * EluInstnt — Light / Dark theme
 * ===============================
 * The active theme is a `data-theme` attribute on <html>. globals.css keeps
 * the dark tokens as the default and swaps them under [data-theme="light"],
 * so every component that reads var(--color-*) follows automatically.
 * Components that need the value in JS (e.g. map tiles) use useTheme(),
 * which re-renders them whenever setTheme() is called.
 *
 * The choice is persisted in localStorage. Storage can be unavailable or
 * cleared, so every access is guarded and the app falls back to dark.
 */

import { useSyncExternalStore } from "react";

const STORAGE_KEY = "elu-theme";
const listeners = new Set();

export function getStoredTheme() {
  try {
    return localStorage.getItem(STORAGE_KEY) === "light" ? "light" : "dark";
  } catch {
    return "dark";
  }
}

export function applyTheme(theme) {
  document.documentElement.dataset.theme = theme;
}

export function getTheme() {
  return document.documentElement.dataset.theme === "light" ? "light" : "dark";
}

export function setTheme(theme) {
  applyTheme(theme);
  try {
    localStorage.setItem(STORAGE_KEY, theme);
  } catch {
    // Storage unavailable — the theme still applies, it just won't persist.
  }
  listeners.forEach((listener) => listener());
}

function subscribe(listener) {
  listeners.add(listener);
  return () => listeners.delete(listener);
}

export function useTheme() {
  const theme = useSyncExternalStore(subscribe, getTheme);
  return { theme, setTheme };
}

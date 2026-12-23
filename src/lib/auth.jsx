/**
 * EluInstnt — Sign-in state
 * ==========================
 * <AuthProvider> owns the session: the bearer token and the signed-in user.
 * The token lives in localStorage when "Remember me" is ticked and in
 * sessionStorage otherwise. Storage can be unavailable, so every access is
 * guarded (signing in still works, it just won't survive a restart).
 *
 * status:
 *   "checking" — a saved token is being verified (the backend may still be booting)
 *   "authed"   — signed in; `user` is { id, email, name, role }
 *   "anon"     — no valid session
 *
 * App.jsx's <RequireAuth> shows the splash while checking and sends anonymous
 * visitors to /login.
 */

import { createContext, useCallback, useContext, useEffect, useMemo, useState } from "react";
import { getCurrentUser, loginRequest, logoutRequest, setAuthToken } from "../api/client.js";

const TOKEN_KEY = "elu-session";
const VERIFY_RETRY_MS = 500;
const VERIFY_MAX_ATTEMPTS = 60; // 30 seconds for the backend to boot

function getStore(kind) {
  try {
    return kind === "local" ? window.localStorage : window.sessionStorage;
  } catch {
    return null;
  }
}

function readToken() {
  for (const kind of ["local", "session"]) {
    try {
      const token = getStore(kind)?.getItem(TOKEN_KEY);
      if (token) return token;
    } catch {
      /* storage unavailable */
    }
  }
  return null;
}

function clearToken() {
  for (const kind of ["local", "session"]) {
    try {
      getStore(kind)?.removeItem(TOKEN_KEY);
    } catch {
      /* storage unavailable */
    }
  }
}

function writeToken(token, remember) {
  clearToken();
  try {
    getStore(remember ? "local" : "session")?.setItem(TOKEN_KEY, token);
  } catch {
    /* storage unavailable — the session lasts until the window closes */
  }
}

const AuthContext = createContext(null);

export function AuthProvider({ children }) {
  const [state, setState] = useState(() => ({
    status: readToken() ? "checking" : "anon",
    user: null,
  }));

  // Verify a saved token. A network error means the backend is still
  // starting, so keep retrying; any HTTP answer settles it.
  useEffect(() => {
    const token = readToken();
    if (!token) return;
    setAuthToken(token);

    let cancelled = false;
    let timer = null;
    let attempts = 0;

    const verify = async () => {
      try {
        const user = await getCurrentUser();
        if (!cancelled) setState({ status: "authed", user });
      } catch (err) {
        if (cancelled) return;
        if (err.response) {
          if (err.response.status === 401) clearToken();
          setAuthToken(null);
          setState({ status: "anon", user: null });
        } else if (++attempts < VERIFY_MAX_ATTEMPTS) {
          timer = setTimeout(verify, VERIFY_RETRY_MS);
        } else {
          console.error("[EluInstnt] Backend failed to start after 30s");
        }
      }
    };
    verify();

    return () => {
      cancelled = true;
      clearTimeout(timer);
    };
  }, []);

  const login = useCallback(async (email, password, remember) => {
    const { token, user } = await loginRequest(email, password, remember);
    writeToken(token, remember);
    setAuthToken(token);
    setState({ status: "authed", user });
    return user;
  }, []);

  const logout = useCallback(async () => {
    try {
      await logoutRequest();
    } catch {
      /* backend unreachable — the token is still dropped locally */
    }
    clearToken();
    setAuthToken(null);
    setState({ status: "anon", user: null });
  }, []);

  const value = useMemo(() => ({ ...state, login, logout }), [state, login, logout]);
  return <AuthContext.Provider value={value}>{children}</AuthContext.Provider>;
}

export function useAuth() {
  const ctx = useContext(AuthContext);
  if (!ctx) throw new Error("useAuth must be used inside <AuthProvider>");
  return ctx;
}

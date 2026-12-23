/**
 * EluInstnt — Globe Scene
 * ========================
 * React wrapper around the three.js lead globe (src/lib/globe.js). Fills its
 * parent; follows the light/dark theme; `onArrive({ city, from })` fires each
 * time a lead arc lands. If WebGL is unavailable the host keeps its CSS glow
 * (.globe-host in landing.css) and nothing else renders.
 */

import { useEffect, useRef, useState } from "react";
import { createGlobe } from "../lib/globe.js";
import { getTheme, useTheme } from "../lib/theme.js";

export default function GlobeScene({ className = "", density, fit, interactive = true, onArrive }) {
  const hostRef = useRef(null);
  const globeRef = useRef(null);
  const onArriveRef = useRef(onArrive);
  const [failed, setFailed] = useState(false);
  const { theme } = useTheme();

  useEffect(() => {
    onArriveRef.current = onArrive;
  }, [onArrive]);

  useEffect(() => {
    let globe;
    try {
      globe = createGlobe(hostRef.current, {
        theme: getTheme(),
        density,
        fit,
        interactive,
        onArrive: (event) => onArriveRef.current?.(event),
      });
    } catch (err) {
      console.warn("[EluInstnt] WebGL unavailable — globe disabled:", err);
      setFailed(true);
      return undefined;
    }
    globeRef.current = globe;
    return () => {
      globe.dispose();
      globeRef.current = null;
    };
  }, [density, fit, interactive]);

  useEffect(() => {
    globeRef.current?.setTheme(theme);
  }, [theme]);

  return (
    <div
      ref={hostRef}
      className={`globe-host${interactive ? " is-interactive" : ""}${failed ? " is-fallback" : ""} ${className}`}
      aria-hidden="true"
    />
  );
}

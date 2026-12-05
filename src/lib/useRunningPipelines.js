/**
 * EluInstnt — running pipelines
 * ==============================
 * Pipelines run on the backend and keep going when the user navigates away
 * from the live view. These hooks poll the run list so screens can point the
 * user back to them instead of looking like the work stopped.
 */

import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { getPipelineRuns } from "../api/client.js";

/**
 * The latest pipeline runs (newest first), polled every `intervalMs`.
 * Returns [runs, refresh]; runs is null until the first load.
 */
export function usePipelineRuns(intervalMs = 10000) {
  const [runs, setRuns] = useState(null);
  const alive = useRef(true);
  const inFlight = useRef(null);

  // A busy backend can stall a request for several seconds; reuse the
  // pending one instead of stacking another on every tick.
  const refresh = useCallback(() => {
    if (!inFlight.current) {
      inFlight.current = getPipelineRuns()
        .then(({ runs: rows }) => {
          if (alive.current) setRuns(rows || []);
        })
        .catch(() => {
          // Backend briefly unavailable — keep the last known list.
        })
        .finally(() => {
          inFlight.current = null;
        });
    }
    return inFlight.current;
  }, []);

  useEffect(() => {
    alive.current = true;
    refresh();
    const id = setInterval(refresh, intervalMs);
    return () => {
      alive.current = false;
      clearInterval(id);
    };
  }, [intervalMs, refresh]);

  return [runs, refresh];
}

export function useRunningPipelines(intervalMs = 10000) {
  const [runs] = usePipelineRuns(intervalMs);
  return useMemo(() => (runs || []).filter((r) => r.status === "running"), [runs]);
}

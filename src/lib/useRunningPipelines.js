/**
 * EluInstnt — running pipelines
 * ==============================
 * Pipelines run on the backend and keep going when the user navigates away
 * from the live view. This hook polls for runs still in progress so screens
 * can point the user back to them instead of looking like the work stopped.
 */

import { useEffect, useState } from "react";
import { getPipelineRuns } from "../api/client.js";

export function useRunningPipelines(intervalMs = 10000) {
  const [running, setRunning] = useState([]);

  useEffect(() => {
    let cancelled = false;
    const load = async () => {
      try {
        const { runs } = await getPipelineRuns();
        if (!cancelled) setRunning((runs || []).filter((r) => r.status === "running"));
      } catch {
        // Backend briefly unavailable — keep the last known list.
      }
    };
    load();
    const id = setInterval(load, intervalMs);
    return () => {
      cancelled = true;
      clearInterval(id);
    };
  }, [intervalMs]);

  return running;
}

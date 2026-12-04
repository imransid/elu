/**
 * EluInstnt — AI overview loader
 * ===============================
 * One fetch of /api/ai/overview shared by the AI configuration and AI modules
 * panels in Settings, with a reload() they both call after a change.
 */

import { useCallback, useEffect, useState } from "react";
import { aiErrorText, getAiOverview } from "../api/client.js";

export function useAiOverview() {
  const [data, setData] = useState(null);
  const [error, setError] = useState(null);

  const reload = useCallback(async () => {
    try {
      setData(await getAiOverview());
      setError(null);
    } catch (e) {
      setError(
        e?.response?.status === 404
          ? "This backend doesn't have the new AI settings yet."
          : aiErrorText(e, "Couldn't load the AI settings."),
      );
    }
  }, []);

  useEffect(() => {
    reload();
  }, [reload]);

  return { data, error, reload };
}

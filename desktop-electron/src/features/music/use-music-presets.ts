import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { useQueryClient } from "@tanstack/react-query";
import { apiRequest } from "../../lib/api";
import {
  ACTIVE_MUSIC_PRESET_KEY,
  MUSIC_PRESETS_KEY,
  readMusicPresets,
  starterPresets,
  type MusicPreset,
} from "./music-presets";
import type { MusicWorkspaceData } from "./music-types";
import { MUSIC_WORKSPACE_KEY, useMusicSettingsCache } from "./use-music-workspace";

/**
 * Saved sessions of the signed-in account.
 *
 * `ready` must only be true once `/settings` was read for this visit: the list
 * is written as a whole, so saving on top of an old copy would lose sessions.
 */
export function useMusicPresets(data: MusicWorkspaceData | undefined, ready: boolean) {
  const queryClient = useQueryClient();
  const cacheSettings = useMusicSettingsCache();
  const [saving, setSaving] = useState(false);
  const seeded = useRef(false);

  const stored = useMemo(() => readMusicPresets(data?.settings), [data?.settings]);
  const presets = useMemo(() => stored ?? [], [stored]);
  const activeId = String(data?.settings[ACTIVE_MUSIC_PRESET_KEY] ?? "");

  const save = useCallback(
    async (next: MusicPreset[], nextActiveId?: string) => {
      const patch: Record<string, unknown> = { [MUSIC_PRESETS_KEY]: next };
      if (nextActiveId !== undefined) patch[ACTIVE_MUSIC_PRESET_KEY] = nextActiveId;
      setSaving(true);
      try {
        // A refresh already on its way would bring the old list back.
        await queryClient.cancelQueries({ queryKey: MUSIC_WORKSPACE_KEY });
        await apiRequest({ method: "PATCH", path: "/settings", body: patch });
        cacheSettings(patch);
      } finally {
        setSaving(false);
      }
    },
    [cacheSettings, queryClient],
  );

  useEffect(() => {
    if (!ready || !data || stored !== null || seeded.current) return;
    const starters = starterPresets(data.profiles, data.descriptions);
    if (starters.length === 0) return;
    seeded.current = true;
    // Not saved now means not shown now; the next visit tries again.
    void save(starters).catch(() => undefined);
  }, [data, ready, save, stored]);

  return { presets, activeId, saving, save };
}

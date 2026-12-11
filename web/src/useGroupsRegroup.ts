import { useCallback, useEffect, useRef, useState, type MutableRefObject } from "react";
import { toast } from "sonner";
import { call, type ChangeResult, type Clip, type Group, type Role } from "./api";
import { orderedGroupClips } from "./clips";
import type { View } from "./components/TopBar";
import {
  createRegroupTracker,
  isCalmMomentForRegroup,
  mergeRegrouped,
  recordRegroupWork,
  type RegroupTracker,
} from "./groupsRegroup";
import { lines, tr } from "./language";
import type { KeyedGroup, Picked } from "./views/GroupsView";

interface UseGroupsRegroupOptions {
  view: View;
  viewNow: MutableRefObject<View>;
  episode: string | null;
  includeOther: boolean;
  groups: KeyedGroup[];
  setGroups: (next: KeyedGroup[]) => void;
  setClips: (next: Clip[]) => void;
  picked: Picked;
  setPicked: (next: Picked | ((p: Picked) => Picked)) => void;
  focus: string | null;
  focusNow: MutableRefObject<string | null>;
  setFocus: (id: string | undefined) => void;
  busy: boolean;
  autoRefresh: boolean;
  roles: Role[];
}

export function useGroupsRegroup({
  view,
  viewNow,
  episode,
  includeOther,
  groups,
  setGroups,
  setClips,
  picked,
  setPicked,
  focus,
  focusNow,
  setFocus,
  busy,
  autoRefresh,
  roles,
}: UseGroupsRegroupOptions) {
  const [pendingGroups, setPendingGroups] = useState<{ forKey: string; groups: Group[] } | null>(
    null,
  );
  const tracker = useRef<RegroupTracker>(createRegroupTracker());
  const seqRef = useRef(0);
  const nextKey = useRef(0);

  const episodeNow = useRef(episode);
  episodeNow.current = episode;
  const includeOtherNow = useRef(includeOther);
  includeOtherNow.current = includeOther;
  const groupsKey = episode ? `groups|${episode}|${includeOther ? 1 : 0}` : "";
  const groupsKeyNow = useRef(groupsKey);
  groupsKeyNow.current = groupsKey;
  const rolesNow = useRef(roles);
  rolesNow.current = roles;
  const autoRefreshNow = useRef(autoRefresh);
  autoRefreshNow.current = autoRefresh;

  const resetForLoad = useCallback((count: number) => {
    nextKey.current = count;
    seqRef.current++;
    setPendingGroups(null);
    tracker.current = createRegroupTracker(rolesNow.current);
  }, []);

  const cancelPending = useCallback(() => {
    seqRef.current++;
    setPendingGroups(null);
  }, []);

  const trackResult = useCallback(
    (result: ChangeResult) => {
      if (viewNow.current !== "groups" || !episodeNow.current || result.undo) return;
      const labeledDelta = Math.max(0, result.updated.length - result.ripple);
      const { next, shouldFetch } = recordRegroupWork(
        tracker.current,
        labeledDelta,
        result.ripple,
        result.state.roles,
      );
      tracker.current = next;
      /* When Auto is off, prepare pending groups after any labeling change so "Update list"
         lights up right away without ever moving cards on its own. */
      if (!shouldFetch && (autoRefreshNow.current || (labeledDelta === 0 && result.ripple === 0)))
        return;
      const ep = episodeNow.current;
      const inc = includeOtherNow.current;
      const forKey = `groups|${ep}|${inc ? 1 : 0}`;
      const seq = ++seqRef.current;
      const extra = inc ? "&include_other=true" : "";
      call<Group[]>(`/api/groups?episode=${encodeURIComponent(ep)}${extra}`)
        .then((fresh) => {
          if (
            seq === seqRef.current &&
            viewNow.current === "groups" &&
            groupsKeyNow.current === forKey
          ) {
            setPendingGroups({ forKey, groups: fresh });
          }
        })
        .catch(() => {});
    },
    [viewNow],
  );

  const applyPending = useCallback(
    (automatic = false) => {
      if (!pendingGroups || pendingGroups.forKey !== groupsKeyNow.current) return;
      const merged = mergeRegrouped(groups, pendingGroups.groups, nextKey.current);
      nextKey.current = merged.nextKey;
      setGroups(merged.groups);
      setClips(merged.groups.flatMap((g) => g.clips));
      setPicked({});
      setPendingGroups(null);
      tracker.current = createRegroupTracker(rolesNow.current);
      const curFocus = focusNow.current;
      if (!curFocus || !merged.groups.some((g) => g.clips.some((c) => c.id === curFocus))) {
        const firstClip = merged.groups[0] ? orderedGroupClips(merged.groups[0])[0]?.id : undefined;
        setFocus(firstClip);
      }
      const msg =
        merged.movedCount > 0
          ? automatic
            ? tr(
                `已自动重新分组，${merged.movedCount} 句已移至「角色」视图`,
                `Regrouped automatically; ${lines(merged.movedCount)} moved to Characters`,
              )
            : tr(
                `已更新分组，${merged.movedCount} 句已移至「角色」视图`,
                `Groups updated; ${lines(merged.movedCount)} moved to Characters`,
              )
          : automatic
            ? tr("已按最新模型自动重新分组", "Regrouped automatically with the latest predictions")
            : tr("已按最新模型更新分组", "Groups updated with the latest predictions");
      toast(msg, { id: "regroup", duration: merged.movedCount > 0 ? 3800 : 3200 });
    },
    [focusNow, groups, pendingGroups, setClips, setFocus, setGroups, setPicked],
  );

  useEffect(() => {
    if (
      autoRefresh &&
      view === "groups" &&
      pendingGroups &&
      pendingGroups.forKey === groupsKey &&
      isCalmMomentForRegroup(groups, picked, focus, busy)
    ) {
      applyPending(true);
    }
  }, [autoRefresh, view, pendingGroups, groupsKey, groups, picked, focus, busy, applyPending]);

  return {
    hasPending: !!pendingGroups,
    resetForLoad,
    cancelPending,
    trackResult,
    applyPending,
  };
}

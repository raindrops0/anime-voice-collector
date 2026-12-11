import type { Group, Role } from "./api";
import type { KeyedGroup, Picked } from "./views/GroupsView";

/* Trigger a background regroup after enough labeling work has accumulated, or once a target
   character crosses 10 confirmed lines. Never on a timer. */
export const REGROUP_LABELED_THRESHOLD = 20;
export const REGROUP_RIPPLE_THRESHOLD = 10;
export const REGROUP_TARGET_CONFIRMED_THRESHOLD = 10;

export interface RegroupTracker {
  labeled: number;
  ripple: number;
  targetConfirmed: Record<string, number>;
}

const targetCounts = (roles: Role[]): Record<string, number> => {
  const out: Record<string, number> = {};
  for (const r of roles) {
    if (r.target) out[r.name] = r.confirmed;
  }
  return out;
};

export const createRegroupTracker = (roles: Role[] = []): RegroupTracker => ({
  labeled: 0,
  ripple: 0,
  targetConfirmed: targetCounts(roles),
});

export function recordRegroupWork(
  tracker: RegroupTracker,
  labeledDelta: number,
  rippleDelta: number,
  roles: Role[],
): { next: RegroupTracker; shouldFetch: boolean } {
  const labeled = tracker.labeled + Math.max(0, labeledDelta);
  const ripple = tracker.ripple + Math.max(0, rippleDelta);
  const nextCounts = targetCounts(roles);
  const hitTargetMilestone = roles.some(
    (r) =>
      r.target &&
      (tracker.targetConfirmed[r.name] ?? 0) < REGROUP_TARGET_CONFIRMED_THRESHOLD &&
      r.confirmed >= REGROUP_TARGET_CONFIRMED_THRESHOLD,
  );
  const shouldFetch =
    labeled >= REGROUP_LABELED_THRESHOLD ||
    ripple >= REGROUP_RIPPLE_THRESHOLD ||
    hitTargetMilestone;
  return {
    next: { labeled, ripple, targetConfirmed: nextCounts },
    shouldFetch,
  };
}

/* Swap pending groups in only at a calm moment: no active mutation, no ticked unlabeled lines, and
   the user is not partway through the focused group (the group is either finished or freshly
   entered with no labeled lines yet). */
export function isCalmMomentForRegroup(
  groups: KeyedGroup[],
  picked: Picked,
  focus: string | null,
  busy: boolean,
): boolean {
  if (busy) return false;
  const hasTicked = groups.some((g) => g.clips.some((c) => !c.label && picked[g.key]?.has(c.id)));
  if (hasTicked) return false;
  if (focus !== null) {
    const currentGroup = groups.find((g) => g.clips.some((c) => c.id === focus));
    if (currentGroup) {
      const hasLabeled = currentGroup.clips.some((c) => !!c.label);
      const hasUnlabeled = currentGroup.clips.some((c) => !c.label);
      if (hasLabeled && hasUnlabeled) return false;
    }
  }
  return true;
}

export interface MergedGroups {
  groups: KeyedGroup[];
  nextKey: number;
  /* Previously unlabeled lines that are no longer in the regrouped list (confident predictions
     that moved to Characters). */
  movedCount: number;
}

/* Keep stable group positions and React keys when most lines match, drop fully labeled groups, and
   report how many previously unlabeled lines left Groups. */
export function mergeRegrouped(
  prev: KeyedGroup[],
  next: Group[],
  nextKeyStart: number,
): MergedGroups {
  const prevUnlabeled = new Set<string>();
  const oldSets = prev.map((g) => {
    const ids = new Set<string>();
    for (const c of g.clips) {
      if (!c.label) {
        ids.add(c.id);
        prevUnlabeled.add(c.id);
      }
    }
    return ids;
  });

  const nextSets = next.map((g) => new Set(g.clips.map((c) => c.id)));
  const allNextIds = new Set<string>();
  for (const s of nextSets) {
    for (const id of s) allNextIds.add(id);
  }

  let movedCount = 0;
  for (const id of prevUnlabeled) {
    if (!allNextIds.has(id)) movedCount++;
  }

  interface Candidate {
    oldIdx: number;
    newIdx: number;
    overlap: number;
    ratio: number;
  }
  const candidates: Candidate[] = [];
  for (let ni = 0; ni < next.length; ni++) {
    const nSet = nextSets[ni];
    if (nSet.size === 0) continue;
    for (let oi = 0; oi < prev.length; oi++) {
      const oSet = oldSets[oi];
      if (oSet.size === 0) continue;
      let overlap = 0;
      for (const id of nSet) {
        if (oSet.has(id)) overlap++;
      }
      if (overlap > 0 && overlap * 2 >= nSet.size && overlap * 2 >= oSet.size) {
        candidates.push({
          oldIdx: oi,
          newIdx: ni,
          overlap,
          ratio: overlap / Math.max(nSet.size, oSet.size),
        });
      }
    }
  }
  candidates.sort(
    (a, b) =>
      b.overlap - a.overlap || b.ratio - a.ratio || a.oldIdx - b.oldIdx || a.newIdx - b.newIdx,
  );

  const matchedOld = new Set<number>();
  const matchedNew = new Map<number, number>();
  for (const c of candidates) {
    if (matchedOld.has(c.oldIdx) || matchedNew.has(c.newIdx)) continue;
    matchedOld.add(c.oldIdx);
    matchedNew.set(c.newIdx, c.oldIdx);
  }

  const placedMatched: Array<{ oldIdx: number; group: KeyedGroup }> = [];
  const unmatched: KeyedGroup[] = [];
  let nextKey = Math.max(nextKeyStart, ...prev.map((g) => g.key + 1));

  for (let ni = 0; ni < next.length; ni++) {
    const oldIdx = matchedNew.get(ni);
    if (oldIdx !== undefined) {
      placedMatched.push({ oldIdx, group: { ...next[ni], key: prev[oldIdx].key } });
    } else {
      unmatched.push({ ...next[ni], key: nextKey++ });
    }
  }
  placedMatched.sort((a, b) => a.oldIdx - b.oldIdx);

  return {
    groups: [...placedMatched.map((p) => p.group), ...unmatched],
    nextKey,
    movedCount,
  };
}

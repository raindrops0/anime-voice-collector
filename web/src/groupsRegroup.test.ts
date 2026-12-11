import { describe, expect, it } from "vitest";
import type { Clip, Group, Role } from "./api";
import {
  REGROUP_LABELED_THRESHOLD,
  REGROUP_RIPPLE_THRESHOLD,
  createRegroupTracker,
  isCalmMomentForRegroup,
  mergeRegrouped,
  recordRegroupWork,
} from "./groupsRegroup";
import type { KeyedGroup } from "./views/GroupsView";

const clip = (id: string, label: string | null = null): Clip => ({
  id,
  episode: "ep01",
  start: 0,
  end: 2,
  duration: 2,
  orig_start: 0,
  orig_end: 2,
  edited: false,
  short: false,
  overlap: false,
  text: id,
  scene: 0,
  voiced: true,
  label,
  rejects: [],
  unusable: false,
  low: null,
  guess: [],
  familiar: null,
  status: label ? "confirmed" : "unlabeled",
  spoken: id,
  spoken_problem: null,
  role: label,
});

const group = (ids: string[], labeledIds: string[] = []): Group => ({
  size: ids.length,
  seconds: ids.length * 2,
  hint: null,
  representatives: [],
  clips: ids.map((id) => clip(id, labeledIds.includes(id) ? "Alice" : null)),
});

const role = (name: string, confirmed: number, target = true): Role => ({
  id: name,
  name,
  named: true,
  pattern: 0,
  target,
  confirmed,
  predicted: 0,
  to_check: 0,
  seconds: confirmed * 2,
  low_seconds: 0,
});

describe("recordRegroupWork", () => {
  it("triggers when labeled lines reach threshold", () => {
    let tracker = createRegroupTracker([role("Alice", 2)]);
    let res = recordRegroupWork(tracker, REGROUP_LABELED_THRESHOLD - 1, 0, [role("Alice", 5)]);
    expect(res.shouldFetch).toBe(false);
    tracker = res.next;

    res = recordRegroupWork(tracker, 1, 0, [role("Alice", 6)]);
    expect(res.shouldFetch).toBe(true);
  });

  it("triggers when ripple reaches threshold", () => {
    const tracker = createRegroupTracker([role("Alice", 2)]);
    const res = recordRegroupWork(tracker, 1, REGROUP_RIPPLE_THRESHOLD, [role("Alice", 3)]);
    expect(res.shouldFetch).toBe(true);
  });

  it("triggers immediately once a target crosses 10 confirmed lines", () => {
    let tracker = createRegroupTracker([role("Alice", 9)]);
    let res = recordRegroupWork(tracker, 1, 0, [role("Alice", 10)]);
    expect(res.shouldFetch).toBe(true);
    tracker = res.next;

    // Subsequent edits above 10 do not re-trigger the milestone every time.
    res = recordRegroupWork(tracker, 1, 0, [role("Alice", 11)]);
    expect(res.shouldFetch).toBe(false);
  });
});

describe("isCalmMomentForRegroup", () => {
  const gs: KeyedGroup[] = [
    { ...group(["c1", "c2"], ["c1", "c2"]), key: 0 },
    { ...group(["c3", "c4"], ["c3"]), key: 1 },
    { ...group(["c5", "c6"]), key: 2 },
  ];

  it("waits while busy, while lines are ticked, or while partway through the focused group", () => {
    expect(isCalmMomentForRegroup(gs, {}, "c1", true)).toBe(false);
    expect(isCalmMomentForRegroup(gs, { 1: new Set(["c4"]) }, "c1", false)).toBe(false);
    expect(isCalmMomentForRegroup(gs, {}, "c4", false)).toBe(false);
  });

  it("allows swap when nothing is ticked and the focused group is finished or untouched", () => {
    expect(isCalmMomentForRegroup(gs, {}, "c1", false)).toBe(true);
    expect(isCalmMomentForRegroup(gs, {}, "c5", false)).toBe(true);
    expect(isCalmMomentForRegroup(gs, {}, null, false)).toBe(true);
  });
});

describe("mergeRegrouped", () => {
  it("preserves stable positions and keys for matching groups, drops fully labeled ones, and counts moved lines", () => {
    const prev: KeyedGroup[] = [
      { ...group(["a1", "a2"], ["a1", "a2"]), key: 10 }, // fully labeled -> dropped
      { ...group(["b1", "b2", "b3"], ["b1"]), key: 11 }, // b2, b3 remain -> matches
      { ...group(["c1", "c2", "c3"]), key: 12 }, // c1, c2 moved to Characters; c3 joins new group
      { ...group(["d1", "d2", "d3"]), key: 13 }, // all 3 remain -> matches
    ];
    const next: Group[] = [
      group(["d1", "d2", "d3"]), // server returned d first
      group(["b2", "b3"]), // server returned b second
      group(["c3", "e1"]), // new group
    ];

    const merged = mergeRegrouped(prev, next, 14);
    // b stays before d (preserving prev order 11 -> 13), new group appended with key 14.
    expect(merged.groups.map((g) => g.key)).toEqual([11, 13, 14]);
    expect(merged.groups.map((g) => g.clips.map((c) => c.id))).toEqual([
      ["b2", "b3"],
      ["d1", "d2", "d3"],
      ["c3", "e1"],
    ]);
    // c1 and c2 were unlabeled in prev and absent from next.
    expect(merged.movedCount).toBe(2);
    expect(merged.nextKey).toBe(15);
  });
});

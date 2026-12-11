import type { Clip, Status } from "./api";
import { tr } from "./language";

/* "Not a target": not any of the target characters. It is a human judgment, labeled with Q. Unsure whether it is a
   target, several people talking with no target among them, cheering and sound effects: all get "other". */
export const OTHER = "__other__";

/* "Ignored": the person cannot tell who it is, such as a passer-by voiced by a target's voice actor. Labeled
   with X. Set aside: not used for training, not exported, not work to do, and listed under Ignored. */
export const IGNORED = "__ignored__";

/* "Not a target" typed as a name, in either language, means the "other" label, not a new character that looks the
   same. "Other", the button's old name, counts too. */
export const otherName = (s: string) =>
  ["不是目标", "not a target", "其他", "other"].includes(s.trim().toLowerCase());

/* How labels that are not character names are shown; for now only "other". */
export type LabelText = Record<string, string>;

export const statusText = (status: Status) =>
  ({
    confirmed: tr("已确认", "Confirmed"),
    auto: tr("高置信度", "Confident"),
    review: tr("低置信度", "Not confident"),
    unlabeled: tr("未预测", "Not guessed yet"),
    skipped: tr("过短（已忽略）", "Too short, ignored"),
    ignored: tr("已忽略", "Ignored"),
    likely_low: tr("疑似低质量（已搁置）", "Maybe low quality, set aside"),
  })[status];

/* The labels stay plain; the exact rules are in the hints, for those who want them. */
export const noVoiceprintTip = () =>
  tr(
    "短于 0.5 秒的片段无法提取声纹，因此模型不做预测",
    "A line shorter than 0.5 seconds has no voiceprint (the numbers the machine uses to recognize a voice), so the machine makes no guess",
  );
export const skippedTip = () =>
  tr(
    "规则：短于 0.7 秒，或台词不超过 2 个音节（如「あっ」「うおーっ」），通常对训练帮助不大，默认忽略且不计入待处理。手动标注后可照常参与训练与导出，标为低质量则不导出",
    "Rule: shorter than 0.7 seconds, or at most 2 syllables of text (such as あっ or うおーっ): usually of little use for training, so ignored by default and not work to do. You can still label one: then it is exported and used for training like any other line, and low quality is still left out",
  );

export const ignoredTip = () =>
  tr(
    "无法判断说话人时（例如路人由目标角色声优配音），可先搁置：不参与训练、不导出，也不计入待处理。按 Backspace 可取消",
    "When you cannot tell who it is (such as a passer-by voiced by a target's voice actor), set it aside: not used for training, not exported, and not work to do. Backspace takes it back",
  );

export const likelyLowTip = () =>
  tr(
    "模型判断该片段很可能质量较低（如背景音重、多人同时说话），已自动搁置：不计入待处理，也不会作为高置信度结果导出。若模型误判，照常标注即可",
    "The machine finds this line very likely low quality (loud background, several people at once and so on), so it is set aside: not work to do, and not exported as a confident guess. If the machine is wrong, just label the character as usual",
  );

export const lowHintTip = (p: number) =>
  tr(
    `模型估计该片段有 ${Math.round(p * 100)}% 的概率质量较低。该提示由你的「质量低」标注学习而来，仅供参考，最终由你决定`,
    `The machine puts the chance of low quality at ${Math.round(p * 100)}%. It learns from the lines you marked low quality; it is only a hint, and the call is yours`,
  );

export const optionalTip = () =>
  tr(
    "可选，有助于模型学习：不计入橙色待处理数。标注这些片段可提升后续说话人与质量预测的准确度",
    "Optional, helps the machine learn: not in the orange count. Labeling them makes the machine's next guesses of who it is, and of low quality, better",
  );

export const maybeLowTip = () =>
  tr(
    "未标注且模型估计可能质量较低的片段（如背景音重、多人同时说话），包含已自动搁置的条目。不计入待处理，也不会被一键确认；若误判照常标注即可",
    "Lines nobody labeled that the machine thinks may be low quality (loud background, several people at once and so on), including the ones it set aside. Not work to do, and never confirmed at once; if it is wrong, just label the character as usual",
  );

/* Under "Ignored" are the short lines the rule leaves out and the lines a person ignored. Labeling a short line does
   not take it out of Scenes' "Ignored"; ignoring a line moves it there. */
export type SkipReason = "rule" | "ignored";

export const skipReason = (clip: Clip): SkipReason | null =>
  clip.label === IGNORED ? "ignored" : clip.short ? "rule" : null;

export const NEEDS_WORK = new Set<Status>(["review", "unlabeled"]);

/* A line nobody labeled that shows the "maybe low quality" hint, or that the machine set aside for it. In both views
   they are one part, "Maybe low quality", so the box and the hint on the lines agree. */
const lowFlagged = (c: Clip) => c.status === "likely_low" || c.low != null;

/* The parts Scenes can show, each with its own tick box. Every line is in exactly one part, so the ticked parts
   show exactly the lines they count: still to do in two kinds (the machine isn't sure, not guessed yet), the
   machine is confident, maybe low quality, labeled by a person (clean or low quality), or skipped for one of two
   reasons. */
export type Part = "review" | "unlabeled" | "auto" | "aside" | "clean" | "low" | SkipReason;

export const WORK_PARTS: Part[] = ["review", "unlabeled"];

export const DONE_PARTS: Part[] = ["clean", "low"];

export const SKIP_PARTS: Part[] = ["rule", "ignored"];

export const PARTS: Part[] = [...WORK_PARTS, "auto", "aside", ...DONE_PARTS, ...SKIP_PARTS];

export const partOf = (clip: Clip): Part =>
  skipReason(clip) ??
  (!clip.label && lowFlagged(clip)
    ? "aside"
    : NEEDS_WORK.has(clip.status)
      ? (clip.status as Part)
      : clip.status === "auto"
        ? "auto"
        : clip.unusable
          ? "low"
          : "clean");

/* Each target character has two choices: clean, and "low quality" (Shift + number). Only targets have it;
   "other" is never exported anyway. There used to be a separate "several people", now merged into low quality. */
export const newTip = () =>
  tr(
    "新建一个目标角色，名字可以以后再起；有画面时接着截头像",
    "Make a new target character; you can name it later. With video, crop an avatar next",
  );
export const lowTip = () =>
  tr(
    "背景音太重、有人同时出声之类，不能进干净数据集。不拿来认人，也不导出",
    "Too much background sound, someone talking at the same time and so on: not fit for a clean dataset. " +
      "Not used to recognize anyone, and left out on export",
  );

export const confidence = (clip: Clip) => clip.guess[0]?.p ?? 0;

export const chanceOf = (clip: Clip, name: string | undefined) =>
  clip.guess.find((g) => g.name === name)?.p ?? 0;

/* The target character the machine finds most likely. "Not a target" does not count. */
export const bestTarget = (clip: Clip) => clip.guess.find((g) => g.name !== OTHER);

export interface Who {
  name: string;
  human: boolean;
  p?: number;
}

/* Who a clip belongs to now: the human label first, else the machine's top guess. */
export function whoOf(clip: Clip): Who | null {
  if (clip.label) return { name: clip.label, human: true };
  if (clip.guess.length) return { name: clip.guess[0].name, human: false, p: clip.guess[0].p };
  return null;
}

/* To check in the Characters view: given to this character by the machine, not yet confirmed, least sure first.
   Lines that may be low quality are not in it: "Confirm the rest" must not confirm them as clean. */
export const pendingOf = (clips: Clip[]) =>
  clips
    .filter((c) => !c.label && !c.maybe && !c.short && !lowFlagged(c))
    .sort((a, b) => confidence(a) - confidence(b));

/* Given to this character by the machine, but maybe low quality (set aside or only hinted); least likely low first. */
export const setAsideOf = (clips: Clip[]) =>
  clips
    .filter((c) => !c.label && !c.maybe && !c.short && lowFlagged(c))
    .sort((a, b) => (a.low ?? 0) - (b.low ?? 0));

/* Given to this character by the machine, but ignored: short by the rule and not labeled, or ignored by a person. In
   the server's order: by time for a target, most like some target first for "Not a target". */
export const skippedOf = (clips: Clip[]) =>
  clips.filter((c) => c.label === IGNORED || (!c.label && c.short));

/* Maybe missed: not given to this character, but with a fair chance of being them. The server already sorted
   them most likely first; they are re-sorted only when the list is updated, so it doesn't jump under your hand. */
export const maybeListOf = (clips: Clip[]) => clips.filter((c) => c.maybe);

/* An old "Not a target" line listed under Maybe missed because it was labeled before the open character became a
   target: it still waits to be rechecked (Q or Enter) until the server's newest Maybe missed list drops it. */
export const needsRecheck = (clip: Clip, missedNextIds?: Set<string> | null) =>
  !!clip.maybe && clip.label === OTHER && (!missedNextIds || missedNextIds.has(clip.id));

/* The lines that join or leave Maybe missed when the server's newest list of them, `missed`, replaces the list's. */
export const missedChanges = (clips: Clip[], missed: Clip[]) => {
  const now = new Set(maybeListOf(clips).map((c) => c.id));
  const next = new Set(missed.map((c) => c.id));
  return [...[...now].filter((id) => !next.has(id)), ...[...next].filter((id) => !now.has(id))];
};

/* The list with the server's newest Maybe missed lines in place of its own, most likely first: a line no longer
   missed stays only if it belongs to the list some other way, which the caller checks. */
export const withMissed = (clips: Clip[], missed: Clip[]) => {
  const next = new Set(missed.map((c) => c.id));
  const rest = clips
    .filter((c) => !next.has(c.id))
    .map((c) => (c.maybe ? { ...c, maybe: false } : c));
  return [...rest, ...missed];
};

/* Confirmed lines in the server's order: by time for a target, most like some target first for "other". */
export const confirmedOf = (clips: Clip[], role: string | null) =>
  clips.filter((c) => c.label === role);

/* A character's lines in the order the Characters list shows them, before the tick boxes filter them. */
export const roleOrder = (clips: Clip[], role: string | null) => [
  ...pendingOf(clips),
  ...maybeListOf(clips),
  ...setAsideOf(clips),
  ...confirmedOf(clips, role),
  ...skippedOf(clips),
];

/* The parts Characters can show for one character, each with its own tick box. Given by the machine and still to do,
   in two kinds: the machine isn't sure, and confident. Then the lines it gave but that may be low quality, the lines
   it may have missed, the confirmed ones, clean or low quality, and the skipped ones, as in Scenes. A short line
   labeled as this character is confirmed here, so its length counts toward theirs. */
export type RolePart = "review" | "auto" | "aside" | "maybe" | "clean" | "low" | SkipReason;

/* The lines counted in orange on the Characters tab, and the ones "Confirm the rest" confirms. */
export const ROLE_WORK_PARTS: RolePart[] = ["review", "auto"];

export const ROLE_PARTS: RolePart[] = [
  "review",
  "auto",
  "aside",
  "maybe",
  "clean",
  "low",
  "rule",
  "ignored",
];

/* Only To do is ticked at first, as in Scenes. The ticks are then remembered in the browser. */
export const ROLE_PARTS_FIRST: RolePart[] = ROLE_WORK_PARTS;

/* Null for a line just labeled as someone else: it is in no part until the list is fetched again. */
export const rolePartOf = (clip: Clip, role: string | null): RolePart | null =>
  clip.label === role
    ? clip.unusable
      ? "low"
      : "clean"
    : clip.label === IGNORED
      ? "ignored"
      : clip.maybe
        ? "maybe"
        : clip.label
          ? null
          : clip.short
            ? "rule"
            : lowFlagged(clip)
              ? "aside"
              : clip.status === "auto"
                ? "auto"
                : "review";

/* Put a group's representative lines (core, farthest boundary, middle) at the top when the group
   has more than 3 lines, so listening to the first 3 verifies the whole cluster. */
export function orderedGroupClips(group: { clips: Clip[]; representatives?: string[] }): Clip[] {
  const reps = group.representatives;
  if (!reps || reps.length === 0 || group.clips.length <= 3) return group.clips;
  const byId = new Map(group.clips.map((c) => [c.id, c]));
  const picked: Clip[] = [];
  const seen = new Set<string>();
  for (const id of reps) {
    const clip = byId.get(id);
    if (clip && !seen.has(id)) {
      picked.push(clip);
      seen.add(id);
    }
  }
  for (const clip of group.clips) {
    if (!seen.has(clip.id)) picked.push(clip);
  }
  return picked;
}

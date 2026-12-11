import { cn } from "cn";
import {
  type CSSProperties,
  memo,
  type ReactNode,
  useCallback,
  useLayoutEffect,
  useRef,
  useState,
} from "react";
import { Button } from "@/components/ui/button";
import { Kbd } from "@/components/ui/kbd";
import { Spinner } from "@/components/ui/spinner";
import type { Clip, Roles } from "../api";
import {
  DONE_PARTS,
  ignoredTip,
  type LabelText,
  lowTip,
  maybeLowTip,
  optionalTip,
  type Part,
  partOf,
  SKIP_PARTS,
  skippedTip,
  statusText,
  WORK_PARTS,
} from "../clips";
import { EpisodeProgress, type Progress } from "../components/EpisodeProgress";
import { Empty } from "../components/Notes";
import { PartFilter, type PartItem } from "../components/PartFilter";
import type { PillLook } from "../looks";
import { Row } from "../components/Row";
import { howLong, stamp } from "../format";
import { lines, tr } from "../language";

interface SceneViewProps {
  clips: Clip[];
  order: string[];
  focus: string | null;
  setFocus: (id: string) => void;
  roles: Roles;
  labelText: LabelText;
  parts: Set<Part>;
  setParts: (parts: Set<Part>) => void;
  onlyWork: boolean;
  toggleOnlyWork: () => void;
  smartOrder?: boolean;
  toggleSmartOrder?: () => void;
  /* The episode's lines have not come yet. */
  loading: boolean;
  flashes: Set<string>;
  episode: string | null;
  progress: Progress;
}

const SceneRow = memo(function SceneRow({
  clip,
  select,
  ...rest
}: {
  clip: Clip;
  roles: Roles;
  labelText: LabelText;
  selected: boolean;
  flash: boolean;
  select: (id: string) => void;
}) {
  return <Row clip={clip} onSelect={() => select(clip.id)} {...rest} />;
});

/* ───────────── Scenes view ───────────── */

export function SceneView({
  clips,
  order,
  focus,
  setFocus,
  roles,
  labelText,
  parts,
  setParts,
  onlyWork,
  toggleOnlyWork,
  smartOrder = false,
  toggleSmartOrder,
  loading,
  flashes,
  episode,
  progress,
}: SceneViewProps) {
  /* The lines of the ticked parts, in scenes, in episode order (or in active-learning order when
     smartOrder is on). */
  const shown = new Set(order);
  const byId = new Map(clips.map((c) => [c.id, c]));
  const scenes: { scene: number; clips: Clip[]; label?: string }[] = [];
  if (smartOrder) {
    const ordered = order.map((id) => byId.get(id)).filter((c): c is Clip => !!c);
    if (ordered.length > 0) {
      scenes.push({
        scene: -1,
        clips: ordered,
        label: tr(
          "高价值优先队列（按信息增益排序）",
          "Smart queue (highest information gain first)",
        ),
      });
    }
  } else {
    for (const clip of clips) {
      if (!shown.has(clip.id)) continue;
      const last = scenes[scenes.length - 1];
      if (!last || last.scene !== clip.scene) scenes.push({ scene: clip.scene, clips: [clip] });
      else last.clips.push(clip);
    }
  }
  const shownClips = scenes.flatMap((s) => s.clips);
  const shownCount = shownClips.length;
  const shownSeconds = shownClips.reduce((s, c) => s + c.duration, 0);
  const count: Record<Part, number> = {
    review: 0,
    unlabeled: 0,
    auto: 0,
    clean: 0,
    low: 0,
    aside: 0,
    rule: 0,
    ignored: 0,
  };
  for (const clip of clips) count[partOf(clip)]++;
  /* A box looks like the status pill on its lines only when all its lines carry that one pill. Too short also holds
     labeled short lines, so it stays plain, and so do the boxes of whole groups. "Maybe someone new" on some lines
     not confident is the same orange. */
  const looks: Partial<Record<Part, PillLook>> = {
    review: "review",
    unlabeled: "unlabeled",
    auto: "auto",
    clean: "confirmed",
    low: "unusable",
    aside: "likely_low",
    ignored: "ignored",
  };
  const one = (part: Part, label: ReactNode, tip?: ReactNode): PartItem<Part> => ({
    keys: [part],
    label,
    count: count[part],
    tip,
    look: looks[part],
  });
  /* Confirmed first, then To do, then the rest. */
  const items: PartItem<Part>[] = [
    {
      keys: DONE_PARTS,
      label: tr("已确认", "Confirmed"),
      count: DONE_PARTS.reduce((n, p) => n + count[p], 0),
      children: [
        one("clean", tr("干净", "Clean")),
        one("low", tr("质量低", "Low quality"), lowTip()),
      ],
    },
    {
      keys: WORK_PARTS,
      label: tr("待处理", "To do"),
      count: WORK_PARTS.reduce((n, p) => n + count[p], 0),
      todo: true,
      tip: tr("需要逐条确认说话人的片段", "Lines that need you to pick the character, one by one"),
      children: [one("unlabeled", statusText("unlabeled")), one("review", statusText("review"))],
      /* On the same line, past a divider: not work to do here, so To do does not tick it. */
      after: [
        one(
          "auto",
          tr("高置信度", "Confident"),
          tr(
            "无需逐条复核；可在「角色」视图按角色集中核对",
            "No need to listen one by one; check them per character in the Characters view",
          ),
        ),
      ],
    },
    {
      keys: ["aside"],
      label: tr("可选", "Optional"),
      count: count.aside,
      tip: optionalTip(),
      children: [one("aside", tr("可能质量低", "Maybe low quality"), maybeLowTip())],
    },
    {
      keys: SKIP_PARTS,
      label: tr("已忽略", "Ignored"),
      count: SKIP_PARTS.reduce((n, p) => n + count[p], 0),
      tip: tr(
        "不计入待处理数量，也不会作为高置信度结果导出",
        "Not work to do, and not exported as confident guesses",
      ),
      children: [
        one("rule", tr("过短", "Too short"), skippedTip()),
        one("ignored", tr("手动忽略", "Ignored by you"), ignoredTip()),
      ],
    },
  ];
  /* The summary stays at the top while scrolling, so each scene header sticks just below it, and a selected
     line scrolls into view below both. Its height changes when it wraps, so it is measured. */
  const head = useRef<HTMLDivElement>(null);
  const [headHeight, setHeadHeight] = useState(0);
  useLayoutEffect(() => {
    const box = head.current;
    if (!box) return;
    const watch = new ResizeObserver(() => setHeadHeight(box.offsetHeight));
    watch.observe(box);
    return () => watch.disconnect();
  }, []);
  /* The same function on every draw, so a line is drawn again only when it changes itself: moving to the next line
     changes two lines, not the whole episode. */
  const latest = useRef(setFocus);
  latest.current = setFocus;
  const select = useCallback((id: string) => latest.current(id), []);
  return (
    <div
      style={{ "--head": `${headHeight}px` } as CSSProperties}
      className="[&_section>*]:scroll-mt-(--head)"
    >
      {/* -top-2 cancels the top padding of the list, so lines don't show through above it, and -mt-2 starts it
          there too: starting below it, it moved up those 8 pixels before it stayed. */}
      <div ref={head} className="sticky -top-2 z-[3] -mt-2 border-b bg-background px-1 pt-5 pb-2">
        {/* The button stays at the top right; only the text beside it wraps. */}
        <div className="flex items-start gap-2.5">
          <div className="flex min-h-7 min-w-0 flex-1 flex-wrap items-center gap-x-2.5 gap-y-1">
            <h2 className="text-base font-semibold">{episode}</h2>
            <EpisodeProgress progress={progress} />
          </div>
          {toggleSmartOrder && (
            <Button
              variant={smartOrder ? "default" : "outline"}
              size="sm"
              className="shrink-0"
              onClick={toggleSmartOrder}
            >
              {tr("高价值优先", "Smart order")}
            </Button>
          )}
          <Button
            variant={onlyWork ? "secondary" : "outline"}
            size="sm"
            className="shrink-0"
            onClick={toggleOnlyWork}
          >
            {onlyWork ? tr("恢复先前筛选", "Back to my ticks") : tr("仅看待处理", "Only to do")}{" "}
            <Kbd>F</Kbd>
          </Button>
        </div>
        <div
          className={cn("mt-1.5", smartOrder && "opacity-55 transition-opacity hover:opacity-100")}
        >
          <PartFilter
            items={items}
            ticked={parts}
            onChange={setParts}
            loading={loading}
            /* What the ticked parts add up to, as in Characters; how many lines each part holds is on its box. */
            end={
              !loading &&
              shownCount > 0 &&
              tr(
                `当前筛选共 ${shownCount} 条，${howLong(shownSeconds)}`,
                `Ticked: ${lines(shownCount)}, ${howLong(shownSeconds)}`,
              )
            }
          />
        </div>
      </div>
      {scenes.length === 0 &&
        (loading ? (
          <Empty>
            <Spinner className="mx-auto size-6" />
          </Empty>
        ) : smartOrder ? (
          <Empty title={tr("当前没有待优先标注的片段", "No high-priority lines left")}>
            <p>
              {tr(
                "可关闭「智能排序」按时间顺序浏览或复查已标注台词。",
                'Turn off "Smart order" to browse or review lines in episode order.',
              )}
            </p>
          </Empty>
        ) : parts.size === 0 ? (
          <Empty title={tr("未勾选筛选条件", "Nothing ticked")}>
            <p>{tr("请在上方勾选需要查看的类别。", "Tick the parts you want to see above.")}</p>
          </Empty>
        ) : onlyWork ? (
          <Empty title={tr("本集已全部处理完成", "This episode is done")}>
            <p>
              {tr(
                "可在上方勾选其他类别回顾，或前往「角色」视图按角色核对模型预测。",
                "Tick more parts above to look back, or check the machine's calls per character in the Characters view.",
              )}
            </p>
          </Empty>
        ) : (
          <Empty title={tr("当前筛选条件下无匹配片段", "No lines in the ticked parts")}>
            <p>{tr("请在上方勾选更多类别。", "Tick more parts above.")}</p>
          </Empty>
        ))}
      {scenes.map((s) => (
        <section key={`${s.scene}-${s.clips[0].id}`}>
          {/* Sticks right under the summary, which sits 0.5rem above the top of the list. */}
          <div className="sticky top-[calc(var(--head)-0.5rem)] z-[2] flex items-center gap-2 bg-background px-1 pt-3.5 pb-1.5 text-xs text-muted-foreground">
            <b className="font-semibold text-foreground/80">
              {s.label ?? tr(`第 ${s.scene + 1} 场`, `Scene ${s.scene + 1}`)}
            </b>
            {!s.label && <span>{stamp(s.clips[0].start)}</span>}
            <span>· {lines(s.clips.length)}</span>
          </div>
          {s.clips.map((clip) => (
            <SceneRow
              key={clip.id}
              clip={clip}
              roles={roles}
              labelText={labelText}
              selected={clip.id === focus}
              flash={flashes.has(clip.id)}
              select={select}
            />
          ))}
        </section>
      ))}
    </div>
  );
}

import { cn } from "cn";
import {
  ArrowUpCircleIcon,
  ChevronDownIcon,
  DownloadIcon,
  FolderOpenIcon,
  MoonIcon,
  PlusIcon,
  SunIcon,
} from "lucide-react";
import type { ReactNode } from "react";
import { Button } from "@/components/ui/button";
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuRadioGroup,
  DropdownMenuRadioItem,
  DropdownMenuItem,
  DropdownMenuSeparator,
  DropdownMenuTrigger,
} from "@/components/ui/dropdown-menu";
import { Kbd } from "@/components/ui/kbd";
import { Spinner } from "@/components/ui/spinner";
import type { UpdateStatus } from "../api";
import { lines, many, tr } from "../language";
import { TODO_COUNT } from "../looks";
import { withKeys } from "./Keys";
import { LanguageButton } from "./LanguageButton";
import { Tip } from "./Tip";

/* Characters has no episode picker beside it; its hint says why. */
const allHint = () =>
  tr(
    "看的是全部集数，不受左边选的集影响。",
    "Covers all episodes, whatever episode is picked on the left. ",
  );

/* The tab says "Groups"; its hint says who made them. */
const groupsHint = () =>
  tr(
    "按声纹自动聚类，同组中仍可能混入其他说话人。",
    "Groups the machine made by itself, by voice; a group may mix people. ",
  );

export type View = "groups" | "scene" | "roles" | "export";

/* Groups and Scenes show the episode picked in the same box; Characters covers all episodes. Export is not a way of
   looking at the lines but a thing to do with them, so it is a button on the right, away from the tabs. */
const EPISODE_VIEWS = (): [View, string, string][] => [
  ["groups", tr("分组", "Groups"), "G"],
  ["scene", tr("场景", "Scenes"), "S"],
];
const ALL_VIEWS = (): [View, string, string][] => [["roles", tr("角色", "Characters"), "O"]];

interface TopBarProps {
  episodes: string[];
  /* Lines still to do in each episode, shown beside it in the episode menu. */
  todo: Record<string, number>;
  episode: string | null;
  setEpisode: (name: string) => void;
  /* Left out in the online demo, which cannot add episodes. */
  onAdd?: () => void;
  /* Open the workspace switcher panel (omitted in online demo). */
  onWorkspaces?: () => void;
  workspaceName?: string;
  /* How many episodes were left unfinished, shown beside "Add an episode". */
  unfinished: number;
  view: View;
  setView: (v: View) => void;
  /* Lines left to check in this episode, shown on the Scenes tab. */
  work: number;
  /* Lines the machine gave the target characters that no one has checked, in all episodes, shown on the
     Characters tab. */
  toCheck: number;
  /* The episode being added, while its dialog is closed. */
  adding: string | null;
  onShowAdding: () => void;
  busy: boolean;
  trainedOn: number;
  targets: number;
  dark: boolean;
  onTheme: () => void;
  onLanguage: () => void;
  onGuide: () => void;
  onHelp: () => void;
  update?: UpdateStatus | null;
  onUpdate?: () => void;
}

/* A box of view tabs, in the look of shadcn's tabs. They stay plain buttons: each one only switches the view. */
function TabBox({ children }: { children: ReactNode }) {
  return (
    <nav
      data-tour="views"
      className="flex flex-none items-center gap-0.5 rounded-lg bg-muted p-[3px]"
    >
      {children}
    </nav>
  );
}

/* The bar at the top. What is left out as the window narrows follows docs/UI_DESIGN.md#layout. */
export function TopBar(p: TopBarProps) {
  const perEpisode = EPISODE_VIEWS().some(([v]) => v === p.view);
  /* The count on the Scenes tab means nothing by itself, so its hint says what it counts. */
  const workHint =
    p.work > 0
      ? tr(
          `。${p.episode} 还有 ${p.work} 条待处理：模型低置信度或未预测。「仅看待处理」筛选的正是这些片段`,
          `. ${lines(p.work)} in ${p.episode} still to do: the machine isn't sure, or has no guess yet. "Only to do" lists them`,
        )
      : "";
  const checkHint =
    p.toCheck > 0
      ? tr(
          `。模型将 ${p.toCheck} 条片段归属给了目标角色，尚未人工核对（全部剧集）`,
          `. ${lines(p.toCheck)} the machine gave the target characters, not checked yet (all episodes)`,
        )
      : "";
  /* The orange count on a tab: what is still to do there. Groups has none, as its lines are the Scenes count. */
  const countOf = (v: View) => (v === "scene" ? p.work : v === "roles" ? p.toCheck : 0);
  const tabs = (list: [View, string, string][]) =>
    list.map(([v, label, key]) => (
      <Tip
        key={v}
        text={withKeys(
          (v === "groups" ? groupsHint() : "") +
            tr(`快捷键 [${key}]`, `Shortcut [${key}]`) +
            (v === "roles" ? allHint() : "") +
            (v === "scene" ? workHint : v === "roles" ? checkHint : ""),
        )}
      >
        <button
          type="button"
          data-tour={`view-${v}`}
          aria-pressed={p.view === v}
          onClick={() => p.setView(v)}
          className={cn(
            "inline-flex h-7 items-center rounded-md px-3 text-sm font-medium whitespace-nowrap text-muted-foreground transition-colors hover:text-foreground",
            p.view === v && "bg-background text-foreground shadow-sm dark:bg-input/30",
          )}
        >
          {label}
          {countOf(v) > 0 && <span className={cn("ml-1.5", TODO_COUNT)}>{countOf(v)}</span>}
        </button>
      </Tip>
    ));
  const themeText = p.dark
    ? tr("换成白天配色", "Switch to light colors")
    : tr("换成夜间配色", "Switch to dark colors");
  return (
    <header className="flex items-center gap-2.5 border-b bg-background px-[18px] py-2.5 max-[860px]:gap-1 max-[860px]:px-2.5">
      <div className="flex flex-none items-center gap-2 font-semibold tracking-wide">
        {/* The logo: a screen with a voice waveform above two subtitle lines. Same drawing as public/favicon.svg. */}
        <svg viewBox="80 64 864 864" className="size-5" aria-hidden="true">
          <rect x="96" y="176" width="832" height="640" rx="128" fill="#25292D" />
          <path
            d="M320 400V448M416 336V512M512 288V560M608 336V512M704 400V448"
            stroke="#5EDBA5"
            strokeWidth="64"
            strokeLinecap="round"
          />
          <path d="M272 664H752M368 736H656" stroke="#FFF" strokeWidth="48" strokeLinecap="round" />
        </svg>
        <span className="max-[860px]:hidden">avoc</span>
      </div>
      {p.onWorkspaces && (
        <Tip
          text={tr(
            `切换工作区（当前：${p.workspaceName ?? ""}）`,
            `Switch workspace (current: ${p.workspaceName ?? ""})`,
          )}
        >
          <Button
            variant="ghost"
            size="sm"
            className="h-7 max-w-36 flex-none gap-1 px-2 text-xs text-muted-foreground hover:text-foreground"
            onClick={p.onWorkspaces}
          >
            <FolderOpenIcon className="size-3.5 shrink-0" />
            <span className="truncate max-[1020px]:hidden">{p.workspaceName}</span>
          </Button>
        </Tip>
      )}
      <TabBox>
        <DropdownMenu>
          <Tip
            text={
              /* Only Characters and Export need a word on what the picker changes. */
              perEpisode
                ? undefined
                : tr(
                    "「角色」和「导出」包括全部集数，换集只影响「分组」和「场景」",
                    "Characters and Export cover all episodes; switching only changes Groups and Scenes",
                  )
            }
          >
            <DropdownMenuTrigger
              className={cn(
                "inline-flex h-7 items-center gap-1 rounded-md bg-background px-2 text-sm whitespace-nowrap outline-none hover:bg-accent focus-visible:ring-[3px] focus-visible:ring-ring/50 dark:bg-input/30",
                perEpisode ? "font-semibold" : "text-muted-foreground",
              )}
            >
              {p.episode}
              <ChevronDownIcon className="size-3.5 opacity-60" />
            </DropdownMenuTrigger>
          </Tip>
          {/* Focus goes nowhere after a pick, so the arrow keys meant for the next line don't open the menu again. */}
          <DropdownMenuContent finalFocus={false} className="w-auto min-w-40">
            {/* At the top, so it is in sight without scrolling past a long list of episodes. */}
            {p.onAdd && (
              <>
                <DropdownMenuItem onClick={p.onAdd}>
                  <PlusIcon />
                  {tr("导入剧集…", "Add an episode…")}
                  {p.unfinished > 0 && (
                    <span className="text-xs text-warning">
                      {tr(`（${p.unfinished} 集未完成）`, `(${p.unfinished} unfinished)`)}
                    </span>
                  )}
                </DropdownMenuItem>
                <DropdownMenuSeparator />
              </>
            )}
            <DropdownMenuRadioGroup value={p.episode} onValueChange={(v) => p.setEpisode(v)}>
              {p.episodes.map((name) => (
                <DropdownMenuRadioItem key={name} value={name} closeOnClick>
                  {name}
                  {/* The same orange count as on the Scenes tab, so the person sees which episodes need work. */}
                  {p.todo[name] > 0 && (
                    <span className={cn("ml-auto", TODO_COUNT)}>{p.todo[name]}</span>
                  )}
                </DropdownMenuRadioItem>
              ))}
            </DropdownMenuRadioGroup>
          </DropdownMenuContent>
        </DropdownMenu>
        {tabs(EPISODE_VIEWS())}
      </TabBox>
      <TabBox>{tabs(ALL_VIEWS())}</TabBox>
      {p.adding && (
        <Button variant="ghost" size="sm" className="flex-none" onClick={p.onShowAdding}>
          <Spinner />
          {tr(`正在导入 ${p.adding}`, `Adding ${p.adding}`)}
        </Button>
      )}
      <span className="flex-1"></span>
      <Tip text={tr("每次标注后模型会自动更新", "The machine retrains after every label")}>
        <span
          className={cn(
            "min-w-0 flex-[0_1_auto] truncate rounded-full border bg-muted px-2.5 py-0.5 text-xs text-muted-foreground",
            p.busy ? "border-primary/40 text-foreground" : "max-[1200px]:hidden",
          )}
        >
          {p.busy
            ? tr("模型更新中…", "Retraining…")
            : p.trainedOn
              ? tr(
                  `已训练 ${p.trainedOn} 条 · ${p.targets} 个目标角色`,
                  `Trained on ${lines(p.trainedOn)} · ${many(p.targets, "target")}`,
                )
              : tr("模型未训练", "Not trained yet")}
        </span>
      </Tip>
      <Tip
        text={withKeys(
          tr(
            "按角色导出已确认的片段（包含全部剧集）。快捷键 [E]",
            "Export the confirmed lines per character, from all episodes. Shortcut [E]",
          ),
        )}
      >
        <Button
          variant={p.view === "export" ? "secondary" : "outline"}
          size="sm"
          className="flex-none"
          aria-pressed={p.view === "export"}
          onClick={() => p.setView("export")}
        >
          <DownloadIcon />
          <span className="max-[860px]:hidden">{tr("导出", "Export")}</span>
        </Button>
      </Tip>
      <LanguageButton onSwitch={p.onLanguage} />
      {p.onUpdate &&
        (() => {
          const hasNew = Boolean(
            p.update &&
            p.update.available &&
            p.update.latest &&
            p.update.latest.version !== p.update.skipped_version,
          );
          const tipText = hasNew
            ? tr(
                `发现新版本 v${p.update?.latest?.version}，点击查看或更新`,
                `New version v${p.update?.latest?.version} available. Click to view or update`,
              )
            : tr(
                `版本与更新（当前 v${p.update?.current_version ?? ""}）`,
                `Updates (current v${p.update?.current_version ?? ""})`,
              );
          return (
            <Tip text={tipText}>
              {hasNew ? (
                <Button
                  variant="outline"
                  size="sm"
                  className="flex-none border-primary/40 bg-primary/10 text-primary hover:bg-primary/15"
                  onClick={p.onUpdate}
                >
                  <ArrowUpCircleIcon />
                  <span>v{p.update?.latest?.version}</span>
                </Button>
              ) : (
                <Button
                  variant="ghost"
                  size="icon-sm"
                  className="flex-none"
                  onClick={p.onUpdate}
                  aria-label={tipText}
                >
                  <ArrowUpCircleIcon />
                </Button>
              )}
            </Tip>
          );
        })()}
      <Tip text={themeText}>
        <Button
          variant="ghost"
          size="icon-sm"
          className="flex-none"
          onClick={p.onTheme}
          aria-label={themeText}
        >
          {p.dark ? <SunIcon /> : <MoonIcon />}
        </Button>
      </Tip>
      <Tip
        text={tr(
          "快速了解主要界面与基本操作",
          "A walk-through of the main parts and the basic steps",
        )}
      >
        <Button
          data-tour="guide"
          variant="ghost"
          size="sm"
          className="flex-none"
          onClick={p.onGuide}
        >
          {tr("指南", "Guide")}
        </Button>
      </Tip>
      <Tip text={tr("全部快捷键", "All shortcuts")}>
        <Button
          variant="ghost"
          size="sm"
          className="flex-none"
          onClick={p.onHelp}
          aria-label={tr("全部快捷键", "All shortcuts")}
        >
          <Kbd>?</Kbd>
        </Button>
      </Tip>
    </header>
  );
}

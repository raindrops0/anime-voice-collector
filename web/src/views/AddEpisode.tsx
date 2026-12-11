import { useEffect, useRef, useState, type FormEvent } from "react";
import {
  call,
  type Adding,
  type AudioTracks,
  type Check,
  type LocalSubtitlesResult,
  type Summary,
  type SubtitleStyles as Styles,
} from "../api";
import { cn } from "cn";
import { CheckIcon, ChevronDownIcon, ChevronRightIcon, CopyIcon, SearchIcon } from "lucide-react";
import { Button } from "@/components/ui/button";
import { Checkbox } from "@/components/ui/checkbox";
import { Dialog, DialogContent, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { Input } from "@/components/ui/input";
import { NativeSelect, NativeSelectOption } from "@/components/ui/native-select";
import { Progress } from "@/components/ui/progress";
import { Spinner } from "@/components/ui/spinner";
import { BatchImport } from "../components/BatchImport";
import { Note } from "../components/Notes";
import { Section } from "../components/Section";
import { Choice } from "../components/Choice";
import { withKeys } from "../components/Keys";
import { PathInput } from "../components/PathInput";
import { SubtitleFinderDialog } from "../components/SubtitleFinder";
import { Tip } from "../components/Tip";
import { minutes, nextEpisodeName } from "../format";
import {
  batchRows,
  isExistingStatus,
  namePrefix,
  type ExistingEpisodes,
  type Kind,
  type Pairs,
} from "../batch";
import {
  currentLanguage,
  languageName,
  languageNames,
  lines,
  many,
  SPOKEN,
  startingStyles,
  tr,
  translationStyles,
} from "../language";
import { needsText, type Purpose } from "../purpose";
import type { Toast } from "../toast";

/* ───────────── Adding an episode ───────────── */

/* The progress of a running add: monospace, scrolling, kept at the bottom. */
const LOG =
  "m-0 max-h-[180px] overflow-y-auto rounded-lg bg-muted px-2.5 py-2 font-mono text-xs break-all whitespace-pre-wrap";

/* What `avoc doctor` finds on this machine. On the first page (`all`) every check is listed with a tick, so the
   person sees the machine is ready before adding anything; in the dialog only problems are shown, and nothing while
   checking or when all is well. Each failed check says what to do; the token gets its steps here, and the offset
   box links up to them. */
function MachineChecks({
  list,
  all,
  onCheck,
  checking,
}: {
  list: Check[] | null;
  all: boolean;
  onCheck: () => void;
  checking: boolean;
}) {
  if (!list && !all) return null;
  const shown = (list ?? []).filter((c) => all || !c.ok);
  if (list && !shown.length) return null;
  return (
    <Section id={MACHINE} title={tr("运行环境检查", "Environment checks")}>
      {!list && <Note>{tr("正在检查运行环境…", "Checking environment…")}</Note>}
      <ul className="m-0 flex list-none flex-col gap-1 p-0 text-[13px]">
        {shown.map((c) => (
          <li
            key={c.text}
            className={cn("flex items-baseline gap-2", !c.ok && c.required && "text-destructive")}
          >
            <span
              className={cn(
                "w-3.5 flex-none font-semibold",
                c.ok ? "text-success" : c.required ? "text-destructive" : "text-warning",
              )}
            >
              {/* A cross for every failed check; red when the tool cannot work without it, orange when only one
                  feature needs it. A system other than Windows gets a question mark: untested, not broken. */}
              {c.ok ? "✓" : c.topic === "system" ? "?" : "✗"}
            </span>
            <span className="flex min-w-0 flex-col gap-1">
              {c.text}
              {!c.ok &&
                (c.topic === "ffmpeg" ? (
                  <FfmpegSteps canInstall={c.can_install} onDone={onCheck} />
                ) : (
                  c.fix && <span className="text-muted-foreground">{c.fix}</span>
                ))}
            </span>
          </li>
        ))}
      </ul>
      {shown.some((c) => !c.ok) && (
        <div>
          <Button type="button" variant="outline" size="sm" disabled={checking} onClick={onCheck}>
            {checking ? tr("正在检查…", "Checking…") : tr("重新检查", "Check again")}
          </Button>
        </div>
      )}
    </Section>
  );
}

/* The id of the machine checks, which the offset box links up to. */
const MACHINE = "machine-checks";

const link = (href: string, text: string) => (
  <a
    href={href}
    target="_blank"
    rel="noreferrer"
    className="text-primary underline underline-offset-2"
  >
    {text}
  </a>
);

const shell = (text: string) => (
  <pre className="mt-1 mb-0 rounded-md bg-background px-2.5 py-1.5 font-mono text-xs whitespace-pre-wrap">
    {text}
  </pre>
);

/* How to install FFmpeg: one click where the server can do it (Windows), then the same steps as `avoc doctor`
   says, Scoop first and by hand second, for those who would rather do it themselves. */
function FfmpegSteps({ canInstall, onDone }: { canInstall: boolean; onDone: () => void }) {
  const [installing, setInstalling] = useState(false);
  const [failed, setFailed] = useState<string | null>(null);
  const install = async () => {
    setInstalling(true);
    setFailed(null);
    try {
      const done = await call<{ ok: boolean; output: string }>("/api/install-ffmpeg", {});
      if (done.ok) onDone();
      else
        setFailed(
          done.output || tr("安装失败，原因未知。", "It did not install, for no clear reason."),
        );
    } catch (error) {
      setFailed((error as Error).message);
    } finally {
      setInstalling(false);
    }
  };
  return (
    <div className="flex flex-col gap-2 rounded-lg border border-destructive/40 bg-destructive/10 px-3.5 py-3 text-[13px] text-foreground">
      <div className="font-semibold">
        {tr(
          "avoc 需要 FFmpeg 读取视频与切分音频，请先安装。",
          "avoc needs it to read videos and cut audio.",
        )}
      </div>
      {canInstall && (
        <div className="flex flex-col items-start gap-1.5">
          <Button type="button" size="sm" disabled={installing} onClick={install}>
            {installing && <Spinner />}
            {installing
              ? tr("正在安装…（约 1–3 分钟）", "Installing… (about 1–3 minutes)")
              : tr("一键安装", "Install it for me in one click")}
          </Button>
          <span className="text-muted-foreground">
            {tr(
              "将通过 Scoop 安装 FFmpeg（若未安装 Scoop 会自动一并安装）。文件保存在用户目录中，无需管理员权限，安装后无需重启 avoc。",
              "It installs FFmpeg with Scoop, installing Scoop first if you have none. Both go in your user folder, need no administrator rights, and avoc needs no restart.",
            )}
          </span>
          {failed && (
            <>
              <span className="text-destructive">
                {tr(
                  "安装失败，输出信息如下。也可按以下步骤手动安装：",
                  "It did not install; here is what it printed. You can also install it yourself with the steps below:",
                )}
              </span>
              <pre className="m-0 max-h-40 w-full overflow-auto rounded-md bg-background px-2.5 py-1.5 font-mono text-xs whitespace-pre-wrap">
                {failed}
              </pre>
            </>
          )}
        </div>
      )}
      <div className={cn(canInstall && "mt-1 font-semibold")}>
        {canInstall
          ? tr("手动安装（推荐通过 Scoop）：", "To install it yourself, Scoop is the easiest:")
          : tr("推荐通过 Scoop 安装：", "The easiest way is Scoop:")}
      </div>
      <ol className="m-0 flex list-decimal flex-col gap-1 pl-5">
        <li>
          {tr(
            "若未安装 Scoop，在 PowerShell 中运行以下命令（",
            "If you have no Scoop yet, install it by running these two lines in PowerShell (",
          )}
          {link("https://scoop.sh", tr("Scoop 官网", "the Scoop site"))}
          {tr("）：", "):")}
          {shell(
            "Set-ExecutionPolicy -ExecutionPolicy RemoteSigned -Scope CurrentUser\nInvoke-RestMethod -Uri https://get.scoop.sh | Invoke-Expression",
          )}
        </li>
        <li>
          {tr("安装 FFmpeg：", "Then run:")}
          {shell("scoop install ffmpeg")}
        </li>
        <li>
          {tr(
            "重新打开终端并启动 avoc，然后点击下方「重新检查」。",
            'Close the terminal, open a new one, start avoc again, then click "check again" below.',
          )}
        </li>
      </ol>
      <div className="text-muted-foreground">
        {tr("也可从 ", "Or, without Scoop, download the Windows build from ")}
        {link("https://ffmpeg.org/download.html", tr("FFmpeg 官网", "the FFmpeg site"))}
        {tr(
          " 下载 Windows 版本，解压后将其 bin 目录添加到 PATH 环境变量，再重启终端与 avoc。",
          ", unzip it and add its bin folder to the PATH environment variable, then restart the terminal and avoc the same way.",
        )}
      </div>
    </div>
  );
}

/* Quote a CLI argument when it holds spaces, quotes, or shell metacharacters. */
function quoteArg(value: string): string {
  const cleaned = value.trim().replace(/^["']|["']$/g, "");
  return /[\s"'&()[\];$|<>]/.test(cleaned) ? `"${cleaned.replace(/"/g, '\\"')}"` : cleaned;
}

/* The command that mirrors the current form options, collapsed by default. */
function AddCommand({
  commands,
  separateCommand,
}: {
  commands: string[];
  separateCommand?: string;
}) {
  const [open, setOpen] = useState(false);
  const [copied, setCopied] = useState<"add" | "sep" | null>(null);
  const text = commands.join("\n");
  const box = useRef<HTMLPreElement>(null);
  const sepBox = useRef<HTMLPreElement>(null);
  const copy = async (
    which: "add" | "sep",
    value: string,
    ref: React.RefObject<HTMLPreElement | null>,
  ) => {
    try {
      await navigator.clipboard.writeText(value);
      setCopied(which);
      setTimeout(() => setCopied(null), 1500);
    } catch {
      if (ref.current) getSelection()?.selectAllChildren(ref.current);
    }
  };
  return (
    <div className="flex flex-col gap-1.5">
      <button
        type="button"
        onClick={() => setOpen((v) => !v)}
        className="flex w-fit cursor-pointer items-center gap-1 text-xs text-muted-foreground hover:text-foreground"
      >
        {open ? (
          <ChevronDownIcon className="size-3.5" />
        ) : (
          <ChevronRightIcon className="size-3.5" />
        )}
        {tr("查看对应命令行（同步当前界面选项）", "Show equivalent CLI command (synced with form)")}
      </button>
      {open && (
        <div className="flex flex-col gap-2">
          <div className="relative">
            <pre
              ref={box}
              className="m-0 max-h-[160px] overflow-auto rounded-lg bg-muted py-2 pr-10 pl-2.5 font-mono text-xs break-all whitespace-pre-wrap text-foreground"
            >
              {text}
            </pre>
            <Tip text={copied === "add" ? tr("已复制", "Copied") : tr("复制", "Copy")}>
              <Button
                type="button"
                variant="ghost"
                size="icon-sm"
                className="absolute top-1 right-1"
                aria-label={copied === "add" ? tr("已复制", "Copied") : tr("复制", "Copy")}
                onClick={() => copy("add", text, box)}
              >
                {copied === "add" ? <CheckIcon /> : <CopyIcon />}
              </Button>
            </Tip>
          </div>
          {separateCommand && (
            <div className="flex flex-col gap-1">
              <Note>
                {tr(
                  "如需提前单独批量分离人声（后续可在上方选择「使用单独的人声文件夹」）：",
                  'To run batch voice separation alone first (then pick "Use a separate vocals folder" above):',
                )}
              </Note>
              <div className="relative">
                <pre
                  ref={sepBox}
                  className="m-0 rounded-lg bg-muted py-2 pr-10 pl-2.5 font-mono text-xs break-all whitespace-pre-wrap text-foreground"
                >
                  {separateCommand}
                </pre>
                <Tip text={copied === "sep" ? tr("已复制", "Copied") : tr("复制", "Copy")}>
                  <Button
                    type="button"
                    variant="ghost"
                    size="icon-sm"
                    className="absolute top-1 right-1"
                    aria-label={copied === "sep" ? tr("已复制", "Copied") : tr("复制", "Copy")}
                    onClick={() => copy("sep", separateCommand, sepBox)}
                  >
                    {copied === "sep" ? <CheckIcon /> : <CopyIcon />}
                  </Button>
                </Tip>
              </div>
            </div>
          )}
        </div>
      )}
    </div>
  );
}

/* null: no subtitle path yet. {}: reading. Otherwise the server's description, or {error}. */
type Found = (Partial<Styles> & { error?: string }) | null;

/* What the server read from the main subtitles: the text encoding, and the styles (the named looks an ASS file
   gives its lines, such as "Default" or "OP"). The ticked styles are cut into clips; they start as the ones picked
   automatically. With a single style there is nothing to choose, so only the line count is shown. */
function SubtitleStyles({
  found,
  chosen,
  setChosen,
}: {
  found: NonNullable<Found>;
  chosen: Set<string>;
  setChosen: (next: Set<string>) => void;
}) {
  /* Subtitle groups often give each sign its own style with a line or two, so only the ticked styles and the next
     few biggest are shown at first. */
  const [all, setAll] = useState(false);
  if (found.error) return <Note warn>{found.error}</Note>;
  if (!found.styles) return <Note>{tr("正在读取字幕…", "Reading the subtitles…")}</Note>;
  const format = (found.format ?? "").toUpperCase();
  const said = languageNames(found.languages ?? []);
  const read = tr(`${format}，${found.encoding}，${said}`, `${format}, ${found.encoding}, ${said}`);
  if (found.styles.length === 0)
    return (
      <Note warn>
        {tr(
          `字幕中未检测到台词（${read}）`,
          `There are no dialogue lines in the subtitles (${read})`,
        )}
      </Note>
    );
  /* Marks such as speaker names that the text cleaning does not know, found in the picked styles. */
  const marked = found.marked && <Note warn>{found.marked}</Note>;
  if (found.styles.length === 1)
    return (
      <>
        <Note>
          {tr(
            `已读取 ${found.styles[0].lines} 句台词（${read}）`,
            `Read ${lines(found.styles[0].lines)} of dialogue (${read})`,
          )}
        </Note>
        {marked}
      </>
    );
  const toggle = (name: string) => {
    const next = new Set(chosen);
    if (next.has(name)) next.delete(name);
    else next.add(name);
    setChosen(next);
  };
  const automatic = found.picked ?? [];
  /* Ordered by the automatic choice, not the ticks, so a row stays put when it is clicked. */
  const picked = (s: { name: string }) => Number(automatic.includes(s.name));
  const ordered = [...found.styles].sort((a, b) => picked(b) - picked(a) || b.lines - a.lines);
  const shown = all
    ? ordered
    : ordered.filter((s, i) => chosen.has(s.name) || i < automatic.length + 3);
  const hidden = ordered.filter((s) => !shown.includes(s));
  const hiddenLines = hidden.reduce((n, s) => n + s.lines, 0);
  return (
    <div className="mt-1.5 flex flex-col gap-1.5">
      <Note>
        {tr(
          `已读取字幕（${read}），系统已自动勾选对话样式（排除歌词、屏幕字等），请核对下方例句。`,
          `The lines in these subtitles (${read}) come in several styles. Ticked styles are cut into clips; leave out song lyrics, signs and such. They are already picked automatically and rarely need changing; just check the sample lines.`,
        )}
      </Note>
      {shown.map((s) => (
        <label
          className="-mx-1.5 flex cursor-pointer items-start gap-2 rounded-md px-1.5 py-0.5 text-[13px] hover:bg-muted/60"
          key={s.name}
        >
          <Checkbox
            className="mt-0.5"
            checked={chosen.has(s.name)}
            onCheckedChange={() => toggle(s.name)}
          />
          <span className="min-w-0">
            <b>{s.name}</b>{" "}
            <span className="text-xs text-muted-foreground">
              {lines(s.lines)} · {minutes(s.first)}–{minutes(s.last)}
            </span>
            <span className="block max-w-[560px] truncate text-xs text-muted-foreground">
              {s.samples.join(" ／ ")}
            </span>
          </span>
        </label>
      ))}
      {hidden.length > 0 && (
        <div>
          <Button type="button" variant="ghost" size="sm" onClick={() => setAll(true)}>
            {tr(
              `展开其余 ${hidden.length} 种样式（共 ${hiddenLines} 句）`,
              `${many(hidden.length, "more style")}, ${lines(hiddenLines)} in all`,
            )}
          </Button>
        </div>
      )}
      {chosen.size === 0 && <Note warn>{tr("请至少勾选一种样式", "Tick at least one")}</Note>}
      {marked}
    </div>
  );
}

/* Ask the server about a path shortly after it stops changing. An answer for an older path is dropped. `null`
   while there is no path or no answer yet. */
type Answer<T> = Partial<T> & { error?: string };

function useAnswer<T>(url: string, path: string): Answer<T> | null {
  const [answer, setAnswer] = useState<{ for: string; found: Answer<T> } | null>(null);
  useEffect(() => {
    const clean = path.trim();
    if (!clean) return;
    let current = true;
    const timer = setTimeout(
      () =>
        call<T>(url, { path: clean })
          .then((found) => current && setAnswer({ for: path, found: found as Answer<T> }))
          .catch(
            (e: Error) =>
              current && setAnswer({ for: path, found: { error: e.message } as Answer<T> }),
          ),
      300,
    );
    return () => {
      current = false;
      clearTimeout(timer);
    };
  }, [url, path]);
  return path.trim() && answer?.for === path ? answer.found : null;
}

/* What was read from the secondary subtitles (display subtitles in the code), so a wrong file shows before the long run, not after it. Their
   dialogue styles are always picked automatically: of a bilingual file, only the translation (see translationStyles). */
function DisplayNote({ path, spoken }: { path: string; spoken: string }) {
  const found = useAnswer<Styles>("/api/subtitle-styles", path);
  if (!found) return null;
  if (found.error) return <Note warn>{found.error}</Note>;
  if (!found.styles) return <Note>{tr("正在读取字幕…", "Reading the subtitles…")}</Note>;
  const shown = translationStyles(found.picked ?? [], found.style_languages ?? {}, spoken);
  const count = found.styles.filter((s) => shown.includes(s.name)).reduce((n, s) => n + s.lines, 0);
  const format = (found.format ?? "").toUpperCase();
  const said = languageNames(found.languages ?? []);
  const read = tr(`${format}，${found.encoding}，${said}`, `${format}, ${found.encoding}, ${said}`);
  return count ? (
    <Note>
      {tr(`已读取 ${count} 句台词（${read}）`, `Read ${lines(count)} of dialogue (${read})`)}
    </Note>
  ) : (
    <Note warn>
      {tr(
        `字幕中未检测到台词（${read}）`,
        `There are no dialogue lines in the subtitles (${read})`,
      )}
    </Note>
  );
}

/* Which audio track the voices are taken from, and the language it speaks. */
function TrackNote({ tracks, spoken }: { tracks: AudioTracks; spoken: string }) {
  if (!tracks.tracks.length)
    return <Note warn>{tr("视频中未检测到音轨", "The video has no audio track")}</Note>;
  const tagged = tracks.tracks.find((t) => t.language === spoken);
  const used = tagged ?? tracks.tracks.find((t) => t.default) ?? tracks.tracks[0];
  const what = [
    used.language ? languageName(used.language) : used.tag || tr("未标注语言", "no language tag"),
    used.title,
  ]
    .filter(Boolean)
    .join(tr("，", ", "));
  return (
    <Note warn={!(tagged || tracks.tracks.length === 1)}>
      {tr(
        `共 ${tracks.tracks.length} 条音轨，使用第 ${used.number + 1} 条（${what}）`,
        `${many(tracks.tracks.length, "audio track")}; the voices are taken from track ${used.number + 1} (${what})`,
      )}
      {!tagged &&
        tracks.tracks.length > 1 &&
        tr(
          `。未找到标注为${languageName(spoken)}的音轨，请确认`,
          `. No track is tagged ${languageName(spoken)}; check it`,
        )}
    </Note>
  );
}

/* Where each episode of a queue stands. */
function QueueList({ queue }: { queue: NonNullable<Adding["queue"]> }) {
  const marks = {
    waiting: ["·", "text-muted-foreground", tr("等待中", "waiting")],
    running: ["▸", "text-primary", tr("导入中", "adding")],
    done: ["✓", "text-success", tr("已完成", "added")],
    failed: ["✗", "text-destructive", tr("失败", "failed")],
    stopped: ["■", "text-muted-foreground", tr("已停止", "stopped")],
  } as const;
  const done = queue.filter((q) => q.state === "done").length;
  return (
    <div className="flex flex-col gap-0.5 text-[13px]">
      <span className="text-xs text-muted-foreground">
        {tr(
          `共 ${queue.length} 集，已完成 ${done} 集`,
          `${done} of ${queue.length} episodes added`,
        )}
      </span>
      <div className="flex flex-wrap gap-x-3.5 gap-y-0.5">
        {queue.map((q) => {
          const [mark, color, said] = marks[q.state];
          return (
            <span key={q.episode} className="whitespace-nowrap">
              <span className={cn("inline-block w-3.5 font-semibold", color)}>{mark}</span>
              {q.episode} <span className="text-xs text-muted-foreground">{said}</span>
            </span>
          );
        })}
      </div>
    </div>
  );
}

export interface AddEpisodeProps {
  state: Summary;
  setState: (state: Summary) => void;
  adding: Adding | null;
  setAdding: (adding: Adding) => void;
  onOpen: (episode: string) => void;
  toast: Toast;
  onPurpose: (purpose: Purpose) => void;
  /* On the first page: list every machine check, not only the problems. */
  allChecks?: boolean;
}

const purposeNames = () => ({
  tts: tr("朗读文字（GPT-SoVITS 等）", "Read text aloud (GPT-SoVITS and such)"),
  audio: tr("仅音频（RVC 等）", "Sound only (RVC and such)"),
});

/* The form for one episode, and the progress of the `avoc add` the server runs for it. `adding` is the server's job
   status, polled by App. */
export function AddEpisode({
  state,
  setState,
  adding,
  setAdding,
  onOpen,
  toast,
  onPurpose,
  allChecks = false,
}: AddEpisodeProps) {
  const text = needsText();
  const [video, setVideo] = useState("");
  const [subtitles, setSubtitles] = useState("");
  const [displaySubtitles, setDisplaySubtitles] = useState("");
  /* How to get the vocals: separate with the built-in model, use the video's audio as-is, or give a vocal file. */
  const [separation, setSeparation] = useState<"separate" | "skip" | "file">("separate");
  const [vocals, setVocals] = useState("");
  const [moveVocals, setMoveVocals] = useState(true);
  /* Always starts empty so each episode's timing is measured on its own instead of carrying over an older offset. */
  const [offset, setOffset] = useState("");
  /* Empty lets the server take the next free epNN. The rule is the server's validate_name. */
  const [name, setName] = useState("");
  const badName = !!name.trim() && !/^[A-Za-z0-9][A-Za-z0-9_-]*$/.test(name.trim());
  const takenName = state.episodes.some((e) => e.name === name.trim());
  const nextName = nextEpisodeName(state.episodes.map((e) => e.name));
  /* The machine checks of `avoc doctor`. Fetched when the form opens and again on "check again"; torch is loaded for
     the GPU check, so the first time can take a few seconds. */
  const [checks, setChecks] = useState<Check[] | null>(null);
  const [checking, setChecking] = useState(false);
  const checkSeq = useRef(0);
  const check = () => {
    const seq = ++checkSeq.current;
    setChecking(true);
    call<Check[]>("/api/doctor")
      .then((list) => {
        if (seq === checkSeq.current) setChecks(list);
      })
      .catch((e: Error) => {
        if (seq === checkSeq.current) {
          setChecks([
            {
              topic: "doctor",
              ok: false,
              required: false,
              can_install: false,
              text: tr(`运行环境检查失败：${e.message}`, `Environment check failed: ${e.message}`),
              fix: "",
            },
          ]);
        }
      })
      .finally(() => {
        if (seq === checkSeq.current) setChecking(false);
      });
  };
  /* The server writes the checks in the page language, so they are fetched again when it changes. */
  const language = currentLanguage();
  useEffect(() => {
    check();
    return () => {
      checkSeq.current += 1;
    };
  }, [language]);
  /* Several episodes at once: a video folder and a subtitle folder, paired by episode number on the server. The
     first ticked episode stands for all of them in the audio track and subtitle style checks below. */
  const [several, setSeveral] = useState(false);
  const [folders, setFolders] = useState<Record<Kind, string>>({
    videos: "",
    subtitles: "",
    display_subtitles: "",
    vocals: "",
  });
  const [filters, setFilters] = useState<Record<Kind, string>>({
    videos: "",
    subtitles: "",
    display_subtitles: "",
    vocals: "",
  });
  const [prefix, setPrefix] = useState(() => namePrefix(state.episodes.map((e) => e.name)));
  const [unticked, setUnticked] = useState(new Set<number>());
  const [pairs, setPairs] = useState<{ for: string; found: Pairs | { error: string } } | null>(
    null,
  );
  const batchVocalsFolder = separation === "file" ? folders.vocals : "";
  const pairsKey = JSON.stringify([
    folders.videos,
    folders.subtitles,
    folders.display_subtitles,
    batchVocalsFolder,
  ]);
  const prevFolders = useRef({
    videos: folders.videos,
    subtitles: folders.subtitles,
    display_subtitles: folders.display_subtitles,
    vocals: batchVocalsFolder,
  });
  useEffect(() => {
    const prev = prevFolders.current;
    const next = {
      videos: folders.videos,
      subtitles: folders.subtitles,
      display_subtitles: folders.display_subtitles,
      vocals: batchVocalsFolder,
    };
    prevFolders.current = next;
    if (prev.videos !== next.videos) setUnticked(new Set());
    setFilters((f) => {
      let changed = false;
      const updated = { ...f };
      for (const k of ["videos", "subtitles", "display_subtitles", "vocals"] as const) {
        if (prev[k] !== next[k] && updated[k] !== "") {
          updated[k] = "";
          changed = true;
        }
      }
      return changed ? updated : f;
    });
  }, [folders.videos, folders.subtitles, folders.display_subtitles, batchVocalsFolder]);
  useEffect(() => {
    if (!several || !folders.videos.trim()) return;
    let current = true;
    const timer = setTimeout(
      () =>
        call<Pairs>("/api/add/pairs", {
          videos: folders.videos,
          subtitles: folders.subtitles,
          display_subtitles: folders.display_subtitles,
          vocals: batchVocalsFolder,
        })
          .then((found) => current && setPairs({ for: pairsKey, found }))
          .catch((e: Error) => current && setPairs({ for: pairsKey, found: { error: e.message } })),
      300,
    );
    return () => {
      current = false;
      clearTimeout(timer);
    };
    // oxlint-disable-next-line react-hooks/exhaustive-deps -- pairsKey stands for the folders
  }, [several, pairsKey]);
  const paired = pairs?.for === pairsKey ? pairs.found : null;
  const foundPairs = paired && "episodes" in paired ? paired : null;
  const existing: ExistingEpisodes = {
    imported: new Set(state.episodes.map((e) => e.name)),
    unfinished: new Set(Object.keys(state.skipped || {})),
    queued: new Set([
      ...(adding?.state === "running" && adding.episode ? [adding.episode] : []),
      ...(adding?.queue ?? [])
        .filter((q) => q.state === "running" || q.state === "waiting")
        .map((q) => q.episode),
    ]),
  };
  const rows = foundPairs
    ? batchRows(foundPairs, prefix, filters, existing, {
        hasSubtitlesFolder: !!folders.subtitles.trim(),
        requireVocals: separation === "file",
      })
    : [];
  const ticked = rows.filter((r) => !r.problem && !unticked.has(r.number));
  const neededEpisodes = rows.filter((r) => !isExistingStatus(r.status)).map((r) => r.number);
  const first = ticked[0];
  const videoPath = several ? (first?.video ?? "") : video;
  const subtitlePath = several ? (first?.subtitles ?? "") : subtitles;
  /* "" lets the audio track's tag decide. */
  const [spoken, setSpoken] = useState("");
  const tracks = useAnswer<AudioTracks>("/api/audio-tracks", videoPath);
  const automatic = tracks?.language || "ja";
  const heard = spoken || automatic;
  const [busy, setBusy] = useState(false);
  /* The server's answer, and the text of the box it answers. */
  const [answer, setAnswer] = useState<{ for: string; found: Found } | null>(null);
  /* "Reading" is worked out here rather than set when the text changes: setting a new {} on every key made
     React stop with "Maximum update depth exceeded" when text arrived fast. */
  const found: Found = !subtitlePath.trim()
    ? null
    : answer?.for === subtitlePath
      ? answer.found
      : {};
  /* Reading text aloud needs each clip's own words, so its main subtitles must be in the language spoken (a
     bilingual file counts). Clips cut from a translation don't line up with the original lines. */
  const wrongLanguage = text && !!found?.languages?.length && !found.languages.includes(heard);
  const [chosen, setChosen] = useState(new Set<string>());
  const log = useRef<HTMLPreElement>(null);
  useEffect(() => {
    if (log.current) log.current.scrollTop = log.current.scrollHeight;
  }, [adding?.lines.length]);
  /* Read the subtitles shortly after the path stops changing. An answer for an older path is dropped. */
  useEffect(() => {
    const path = subtitlePath.trim();
    if (!path) return;
    let current = true;
    const timer = setTimeout(
      () =>
        call<Styles>("/api/subtitle-styles", { path })
          .then((f) => {
            if (current) setAnswer({ for: subtitlePath, found: f });
          })
          .catch((e: Error) => {
            if (current) setAnswer({ for: subtitlePath, found: { error: e.message } });
          }),
      300,
    );
    return () => {
      current = false;
      clearTimeout(timer);
    };
  }, [subtitlePath]);
  /* Tick the starting styles when the subtitles are read, and again when the language spoken becomes known or is
     changed, since it decides which half of a bilingual file is cut. */
  const read = answer?.found;
  useEffect(() => {
    if (read?.picked)
      setChosen(new Set(startingStyles(read.picked, read.style_languages ?? {}, heard, text)));
  }, [read, heard, text]);
  const [finderRole, setFinderRole] = useState<"main" | "display" | null>(null);
  const [localAnswer, setLocalAnswer] = useState<{
    for: string;
    found: LocalSubtitlesResult;
  } | null>(null);
  const localTarget = several ? folders.videos : video;
  useEffect(() => {
    const path = localTarget.trim();
    if (!path) return;
    let current = true;
    const timer = setTimeout(
      () =>
        call<LocalSubtitlesResult>("/api/subtitles/local", { path })
          .then((f) => {
            if (current) setLocalAnswer({ for: localTarget, found: f });
          })
          .catch(() => {}),
      300,
    );
    return () => {
      current = false;
      clearTimeout(timer);
    };
  }, [localTarget]);
  const localSubs =
    localTarget.trim() && localAnswer?.for === localTarget ? localAnswer.found : null;
  const progress = useRef<HTMLDivElement>(null);
  const run = async (body: object, url = "/api/add") => {
    setBusy(true);
    try {
      /* The first add also fixes what the voices are for. */
      if (!state.purpose)
        setState(await call<Summary>("/api/purpose", { purpose: text ? "tts" : "audio" }));
      setAdding(await call<Adding>(url, body));
      /* The button is at the bottom and the progress at the top: bring the progress into view, or nothing seems to
         happen. */
      requestAnimationFrame(() =>
        progress.current?.scrollIntoView({ behavior: "smooth", block: "nearest" }),
      );
    } catch (e) {
      toast((e as Error).message, true);
    }
    setBusy(false);
  };
  const start = (e: FormEvent) => {
    e.preventDefault();
    const seconds = offset.trim() === "" ? null : Number(offset);
    if (seconds !== null && !Number.isFinite(seconds)) {
      toast(
        tr("字幕偏移须为数字，例如 -0.95", "The subtitle offset must be a number, such as -0.95"),
        true,
      );
      return;
    }
    /* While the subtitles are still being read, or could not be read, the server picks the styles itself. */
    const styles = found?.styles
      ? found.styles.map((s) => s.name).filter((n) => chosen.has(n))
      : null;
    if (several) {
      /* Left as picked automatically, each episode picks its own: the counts differ, and a style with few lines in
         the first episode may have none in another. */
      const starting = read?.picked
        ? startingStyles(read.picked, read.style_languages ?? {}, heard, text)
        : [];
      const same = styles?.length === starting.length && starting.every((s) => chosen.has(s));
      run(
        {
          episodes: ticked.map((r) => ({
            name: r.name,
            video: r.video,
            subtitles: r.subtitles,
            display_subtitles: r.display ?? "",
            vocals: separation === "file" ? (r.vocals ?? "") : "",
          })),
          offset: seconds,
          styles: same ? null : styles,
          spoken: spoken || null,
          skip_separation: separation === "skip",
          move_vocals: separation === "file" && moveVocals,
        },
        "/api/add/queue",
      );
      return;
    }
    run({
      video,
      subtitles,
      display_subtitles: displaySubtitles,
      vocals: separation === "file" ? vocals : "",
      skip_separation: separation === "skip",
      move_vocals: separation === "file" && moveVocals,
      offset: seconds,
      styles,
      spoken: spoken || null,
      name: name.trim(),
    });
  };
  const stop = async () => {
    setBusy(true);
    try {
      setAdding(await call<Adding>("/api/add/stop", {}));
    } catch (e) {
      toast((e as Error).message, true);
    }
    setBusy(false);
  };
  const forget = async (episode: string) => {
    setBusy(true);
    try {
      setState(await call<Summary>("/api/add/forget", { episode }));
    } catch (e) {
      toast((e as Error).message, true);
    }
    setBusy(false);
  };
  const running = adding?.state === "running";
  /* The episode being added now is shown in the box above, not here as well. */
  const unfinished = Object.entries(state.skipped || {}).filter(
    ([name]) => !(running && name === adding?.episode),
  );
  /* What is kept after it ended without finishing. The slowest step, cutting the clips, is kept only once it is
     done; stopped partway, it starts over. */
  const kept = adding?.cut
    ? tr(
        "已切分的片段与已计算的声纹均已保留，可在下方「未完成的剧集」中点击「继续处理」从断点恢复。",
        "The clips and the voiceprints already done are kept. Press Carry on under Unfinished episodes to go on from where it stopped.",
      )
    : tr(
        "片段切分阶段尚未完成，未保留中间产物。点击「继续处理」将从头开始切分。",
        "Cutting the clips was not finished, so nothing is kept. Pressing Carry on under Unfinished episodes cuts them again from the start.",
      );
  const after =
    adding?.state === "failed"
      ? tr(
          `请先排查上述原因：若文件无误可点击「继续处理」，如需更换文件请在下方重新选择后点击「开始」。${kept}`,
          `Fix the problem, then try again: if the files are right, press Carry on; to use other files, fill in the form below and press Start. ${kept}`,
        )
      : kept;
  const trackNote =
    tracks &&
    (tracks.error ? (
      <Note warn>{tracks.error}</Note>
    ) : (
      tracks.tracks && (
        <>
          {several && first && (
            <Note>{tr(`以 ${first.name} 为例：`, `Taking ${first.name} as an example:`)}</Note>
          )}
          <TrackNote tracks={tracks as AudioTracks} spoken={heard} />
        </>
      )
    ));
  const heading =
    adding &&
    {
      idle: "",
      running: tr(`正在导入 ${adding.episode}…`, `Adding ${adding.episode}…`),
      done: tr(`${adding.episode} 导入完成`, `${adding.episode} is added`),
      failed: tr(`${adding.episode} 导入失败`, `${adding.episode} failed`),
      stopped: tr(`${adding.episode} 已停止`, `${adding.episode} was stopped`),
    }[adding.state];
  const barMatch = adding?.bar?.match(/(\d{1,3})%/);
  const barPct = barMatch ? Math.max(0, Math.min(100, Number(barMatch[1]))) : null;
  const stageText = (() => {
    if (!adding || !running) return "";
    if (adding.cut) return tr("当前阶段：计算声纹与质量特征", "Stage: computing voiceprints");
    const recent = adding.lines.slice(-6).join("\n").toLowerCase();
    const skippedSep =
      recent.includes("跳过人声分离") || recent.includes("skipping voice separation");
    if (recent.includes("align") || recent.includes("offset") || recent.includes("对齐"))
      return tr("当前阶段：对齐字幕时间轴", "Stage: aligning subtitles");
    if (!skippedSep && (recent.includes("separat") || recent.includes("分离")))
      return tr("当前阶段：分离人声", "Stage: separating vocals");
    if (skippedSep)
      return tr("当前阶段：提取音轨并切分片段", "Stage: extracting audio and cutting clips");
    if (recent.includes("extract") || recent.includes("ffmpeg") || recent.includes("提取"))
      return tr("当前阶段：提取音频轨道", "Stage: extracting audio");
    return tr("当前阶段：准备处理剧集", "Stage: preparing episode");
  })();
  const queueTotal = adding?.queue?.length ?? 0;
  const queueDone = adding?.queue?.filter((q) => q.state === "done").length ?? 0;
  const overallPct =
    queueTotal > 1 ? Math.round(((queueDone + (barPct ?? 0) / 100) / queueTotal) * 100) : barPct;
  const skipSep = separation !== "separate";
  const countToAdd = several ? ticked.length : 1;
  const estimateNote =
    countToAdd > 0 && (several || !running)
      ? skipSep
        ? several
          ? tr(
              `预计耗时：已跳过人声分离，共 ${countToAdd} 集，约 ${countToAdd}–${countToAdd * 3} 分钟。`,
              `Estimated time: built-in separation skipped; ~${countToAdd}–${countToAdd * 3} min for ${many(countToAdd, "episode")}.`,
            )
          : tr(
              "预计耗时：已跳过人声分离，约 1–3 分钟。",
              "Estimated time: built-in separation skipped; ~1–3 min for one episode.",
            )
        : several
          ? tr(
              `预计耗时：独立显卡每集约 10–15 分钟，共 ${countToAdd} 集约 ${countToAdd * 10}–${countToAdd * 15} 分钟（仅 CPU 会更慢）；首次使用建议先导入 1 集确认效果。`,
              `Estimated time: ~10–15 min per episode on GPU (~${countToAdd * 10}–${countToAdd * 15} min for ${many(countToAdd, "episode")}; slower on CPU). First-time users are advised to start with 1 episode.`,
            )
          : tr(
              "预计耗时：独立显卡约 10–15 分钟（仅 CPU 会更慢）。",
              "Estimated time: ~10–15 min on GPU (slower on CPU).",
            )
      : null;
  return (
    <div className="flex flex-col gap-6">
      {adding && adding.state !== "idle" && (
        <div
          ref={progress}
          className={cn(
            "flex flex-col gap-2 rounded-xl border px-3 py-2.5",
            adding.state === "done" && "bg-success/10",
            adding.state === "failed" && "border-destructive",
          )}
        >
          <div className="flex items-center gap-2.5">
            <b>{heading}</b>
            <span className="text-xs text-muted-foreground">{minutes(adding.seconds)}</span>
            <span className="flex-1"></span>
            {running && (
              <Button variant="outline" size="sm" disabled={busy} onClick={stop}>
                {tr("停止", "Stop")}
              </Button>
            )}
            {adding.state === "done" &&
              adding.episode &&
              state.episodes.some((e) => e.name === adding.episode) && (
                <Button size="sm" onClick={() => onOpen(adding.episode as string)}>
                  {tr(`打开 ${adding.episode}`, `Open ${adding.episode}`)}
                </Button>
              )}
          </div>
          {running && (
            <div className="flex flex-col gap-1">
              <div className="flex items-center justify-between text-xs text-muted-foreground tabular-nums">
                <span>{stageText}</span>
                <span>{overallPct !== null ? `${overallPct}%` : tr("处理中…", "Working…")}</span>
              </div>
              <Progress value={overallPct} />
            </div>
          )}
          {(adding.queue?.length ?? 0) > 1 && <QueueList queue={adding.queue ?? []} />}
          <pre className={LOG} ref={log}>
            {adding.lines.join("\n") || tr("正在启动…", "Starting…")}
          </pre>
          {running && adding.bar && (
            <Note className="overflow-hidden font-mono text-ellipsis whitespace-pre">
              {adding.bar}
            </Note>
          )}
          {adding.state === "failed" && adding.errors?.length > 0 && (
            <pre className={cn(LOG, "bg-destructive/10 text-destructive")}>
              {adding.errors.slice(-15).join("\n")}
            </pre>
          )}
          {running && (
            <Note>
              {state.episodes.length > 0
                ? tr(
                    "可关闭此窗口继续标注其他剧集，完成后会收到提示。",
                    "You can close this and keep labeling other episodes; you will be told when it is done.",
                  )
                : tr(
                    "完成后可直接在此打开该剧集。",
                    "When it is done, open the episode from here.",
                  )}{" "}
              {adding.cut
                ? tr(
                    "片段切分已完成，此时停止可从断点继续。",
                    "The clips are cut; if it stops now, the next run goes on from here.",
                  )
                : tr(
                    "人声分离与片段切分期间停止，下次需重新开始。",
                    "If stopped during vocal separation or clip cutting, the next run starts over.",
                  )}
            </Note>
          )}
          {(adding.state === "failed" || adding.state === "stopped") && <Note>{after}</Note>}
        </div>
      )}
      {unfinished.length > 0 && (
        <Section title={tr("未完成的剧集", "Unfinished episodes")}>
          {unfinished.length > 1 && (
            <div>
              <Button
                variant="outline"
                size="sm"
                disabled={busy || running}
                onClick={() => run({ resume: unfinished.map(([name]) => name) }, "/api/add/queue")}
              >
                {tr("全部继续处理（依次执行）", "Carry on with all, one after another")}
              </Button>
            </div>
          )}
          {unfinished.map(([name, why]) => (
            <div className="mt-1 flex items-center gap-2.5" key={name}>
              <b>{name}</b>
              <span className="flex-1 text-xs text-muted-foreground">{why}</span>
              <Button
                variant="outline"
                size="sm"
                disabled={busy || running}
                onClick={() => run({ resume: name })}
              >
                {tr("继续处理", "Carry on")}
              </Button>
              {state.not_cut?.includes(name) && (
                <Tip
                  text={tr(
                    "删除该剧集的记录与未完成的文件",
                    "Delete its record and half-built files",
                  )}
                >
                  <Button
                    variant="ghost"
                    size="sm"
                    disabled={busy || running}
                    onClick={() => forget(name)}
                  >
                    {tr("移除", "Give up")}
                  </Button>
                </Tip>
              )}
            </div>
          ))}
        </Section>
      )}
      <MachineChecks list={checks} all={allChecks} onCheck={check} checking={checking} />
      <form className="flex flex-col gap-6" onSubmit={start}>
        <Section title={tr("数据集用途", "What the voices are for")}>
          {/* Chosen once, before the first episode; after that only shown. */}
          {state.purpose ? (
            <>
              <div className="text-sm font-medium">{purposeNames()[state.purpose]}</div>
              <Note>
                {tr(
                  "创建工作区时已选定，当前工作区的所有剧集均按此用途收集，暂不支持中途更改。",
                  "Chosen at the start; every episode in this workspace is collected this way. Switching midway is not supported yet.",
                )}
              </Note>
            </>
          ) : (
            <>
              <Choice<Purpose>
                value={text ? "tts" : "audio"}
                options={[
                  ["audio", purposeNames().audio],
                  ["tts", purposeNames().tts],
                ]}
                onPick={onPurpose}
              />
              <ul className="flex list-disc flex-col gap-1 pl-5 text-[13px] text-muted-foreground">
                <li>
                  <b className="font-semibold text-foreground">{purposeNames().audio}</b>
                  {tr(
                    "：仅收集角色音频，用于训练变声模型（将他人声音转换为该角色音色）。主字幕语言不限。",
                    ": collects only the character's voice, to train a voice-changing model, which turns someone else's speech into this character's voice. Subtitles in any language will do.",
                  )}
                </li>
                <li>
                  <b className="font-semibold text-foreground">{purposeNames().tts}</b>
                  {tr(
                    "：同时收集角色音频与对应台词文本，用于训练语音合成模型。主字幕须为视频原声语言（如日语动画需使用日语字幕）。",
                    ": collects each line together with the words actually said, to train a text-to-speech model that has this character read any text you give it. The main subtitles must be in the video's original language: Japanese subtitles for a Japanese anime.",
                  )}
                </li>
              </ul>
              {/* The one choice that cannot be undone later, so it is said plainly before anything is picked. */}
              <Note warn={!text}>
                <b className="mb-1 block text-base">
                  {tr(
                    "请先确认用途（不确定时建议选择「朗读文字」）",
                    'Decide first: if unsure, choose "Read text aloud".',
                  )}
                </b>
                {tr(
                  "选择「朗读文字」后，导出时仍可仅导出音频；选择「仅音频」则不会收集原声台词，后续无法转为朗读文字。导入第一集后将无法更改。",
                  'With "Read text aloud", Export can still fall back to sound only, for RVC. With "Sound only", Export cannot move up to reading text aloud, because the words were never collected. Once the first episode starts, this cannot be changed.',
                )}
              </Note>
            </>
          )}
        </Section>
        <Section title={tr("导入模式", "How many episodes")}>
          <Choice
            value={several ? "many" : "one"}
            options={[
              ["one", tr("单集导入", "One")],
              ["many", tr("批量导入", "Several, one after another")],
            ]}
            onPick={(v) => setSeveral(v === "many")}
          />
        </Section>
        {!several && (
          <Section title={tr("视频文件", "Video file")}>
            <PathInput
              kind="video"
              value={video}
              onChange={setVideo}
              placeholder={tr("视频文件路径", "Path to the video file")}
              toast={toast}
            />
            {trackNote}
          </Section>
        )}
        {several && (
          <BatchImport
            folders={folders}
            setFolders={setFolders}
            filters={filters}
            setFilters={setFilters}
            prefix={prefix}
            setPrefix={setPrefix}
            paired={paired}
            foundPairs={foundPairs}
            rows={rows}
            existing={existing}
            unticked={unticked}
            setUnticked={setUnticked}
            onOpenFinder={(role) => setFinderRole(role)}
            trackNote={first ? trackNote : null}
            toast={toast}
          />
        )}
        <Section title={tr("说话语言", "Language the characters speak")}>
          {/* Each language once. The one the audio track gives (Japanese when it has no tag) is marked, and
              picking it again goes back to letting the track decide. */}
          <NativeSelect
            className="max-w-fit"
            value={heard}
            onChange={(e) => setSpoken(e.target.value === automatic ? "" : e.target.value)}
          >
            {[...new Set([automatic, ...SPOKEN])].map((code) => (
              <NativeSelectOption key={code} value={code}>
                {languageName(code)}
                {code === automatic &&
                  (tracks?.language
                    ? tr("（来自音轨标注）", " (as the audio track says)")
                    : tr("（音轨未标注时默认）", " (when the audio track doesn't say)"))}
              </NativeSelectOption>
            ))}
          </NativeSelect>
          <Note>
            {tr(
              "通常无需修改；若视频包含原声与配音多条音轨，请选择需要收集的语言。",
              "Usually leave it as is. If the video has both the original voices and a dub, pick the language of the voices you want.",
            )}
          </Note>
        </Section>
        <Section title={tr("人声分离", "Voice separation")}>
          <Choice<"separate" | "skip" | "file">
            value={separation}
            options={
              several
                ? [
                    ["separate", tr("内置分离", "Built-in separation")],
                    ["skip", tr("已是纯人声（跳过）", "Already vocals (skip)")],
                    ["file", tr("使用单独的人声文件夹", "Use a separate vocals folder")],
                  ]
                : [
                    ["separate", tr("内置分离", "Built-in separation")],
                    ["skip", tr("已是纯人声（跳过）", "Already vocals (skip)")],
                    ["file", tr("使用单独的人声文件", "Use a separate vocal file")],
                  ]
            }
            onPick={setSeparation}
          />
          {!several && separation === "file" && (
            <PathInput
              kind="audio"
              value={vocals}
              onChange={setVocals}
              placeholder={tr(
                "人声音频文件路径（WAV / FLAC 等）",
                "Path to the vocal audio file (WAV / FLAC)",
              )}
              toast={toast}
            />
          )}
          {several && separation === "file" && (
            <PathInput
              kind="folder"
              value={folders.vocals}
              onChange={(v) => setFolders({ ...folders, vocals: v })}
              placeholder={tr(
                "人声音频所在文件夹（按集数自动配对，如 avoc separate 的输出目录）",
                "Folder with vocal audio files (paired by episode number, e.g. from avoc separate)",
              )}
              toast={toast}
            />
          )}
          {separation === "file" && (
            <label className="mt-1 flex w-fit cursor-pointer items-center gap-2 text-[13px] text-foreground select-none">
              <Checkbox checked={moveVocals} onCheckedChange={(v) => setMoveVocals(v === true)} />
              <span>
                {tr(
                  "切分成功后将人声文件移动到每集的 separated 目录",
                  "Move the vocal file into each episode's separated folder after cutting succeeds",
                )}
              </span>
            </label>
          )}
          <Note>
            {separation === "skip"
              ? tr(
                  "直接使用视频音轨作为人声，跳过内置分离。适用于已通过外部工具分离人声的视频，可节省时间并避免二次处理损伤音质。",
                  "Uses the video's audio track directly as vocals without running separation. Use this when the video's audio was already separated in another tool, to save time and avoid separating twice.",
                )
              : separation === "file"
                ? several
                  ? tr(
                      "跳过内置分离，按集数配对使用该文件夹中的人声音频（可用 `avoc separate <视频文件夹>` 提前批量生成）。每集的采样率与时长需与对应视频音轨一致。",
                      "Skips built-in separation and pairs vocal files from this folder by episode number (can be pre-generated with `avoc separate <video-folder>`). Sample rate and duration must match each video.",
                    )
                  : tr(
                      "跳过内置分离，直接使用该人声文件切分片段并导出。其采样率与时长需与视频音轨一致。",
                      "Skips built-in separation and cuts clips from this vocal file instead. Its sample rate and duration must match the video's audio track.",
                    )
                : tr(
                    "使用内置模型从视频音轨分离人声；若视频音轨已是纯人声，可选择「已是纯人声（跳过）」以加快处理。",
                    'Separates vocals from the video\'s audio with the built-in model. If the video already has separated vocals, choose "Already vocals (skip)".',
                  )}
          </Note>
        </Section>
        <Section title={tr("主字幕", "Main subtitles")} aside="ASS / SRT">
          {several ? (
            first && (
              <Note>
                {tr(
                  `以下预览取自 ${first.name}。保持默认勾选时，每集将各自自动选择样式；若手动调整，则所有剧集统一使用所选样式。`,
                  `Below is what was read from ${first.name}. Left as they are, each episode picks its own styles; once changed, every episode uses the ticked ones.`,
                )}
              </Note>
            )
          ) : (
            <div className="flex flex-wrap items-center gap-1.5">
              <PathInput
                className="min-w-[200px] flex-1"
                kind="subtitles"
                value={subtitles}
                onChange={setSubtitles}
                placeholder={tr("主字幕文件路径", "Path to the main subtitles")}
                toast={toast}
              />
              <Button type="button" variant="outline" onClick={() => setFinderRole("main")}>
                <SearchIcon className="mr-1 size-4" />
                {tr("自动查找", "Auto-find")}
              </Button>
            </div>
          )}
          {!found && (
            <Note>
              {text
                ? tr(
                    "按主字幕时间轴切分片段。请使用与说话语言一致的字幕（如日语），以确保导出台词文本准确。",
                    "Lines are cut by the main subtitles: each entry becomes one clip, at its times. Best in the language the characters speak (usually Japanese), so the text matches on export.",
                  )
                : tr(
                    "按主字幕时间轴切分片段。",
                    "Lines are cut by the main subtitles: each entry becomes one clip, at its times.",
                  )}
            </Note>
          )}
          {found && (
            <SubtitleStyles
              key={subtitlePath}
              found={found}
              chosen={chosen}
              setChosen={setChosen}
            />
          )}
          {found?.languages?.length === 1 && found.languages[0] === heard && (
            <Note>
              {text
                ? tr(
                    "主字幕与说话语言一致，将直接作为导出台词；含双人对话标记（如「－」或说话人名称）的条目会自动拆分。",
                    "The main subtitles are in the language spoken, so each clip's text is its own line. An entry where two people speak (marked with a dash or a name) is cut into one clip per person.",
                  )
                : tr(
                    "主字幕与说话语言一致；含双人对话标记（如「－」或说话人名称）的条目会自动拆分。",
                    "The main subtitles are in the language spoken: an entry where two people speak (marked with a dash or a name) is cut into one clip per person.",
                  )}
            </Note>
          )}
          {wrongLanguage && found?.languages && (
            <Note warn>
              {tr(
                `「朗读文字」用途要求主字幕与说话语言一致：当前字幕为${languageNames(found.languages)}，本集说话语言为${languageName(heard)}。请更换为${languageName(heard)}字幕，可将当前文件填入下方「辅助字幕」供标注参考。${state.purpose ? "" : "若仅需音频，请在上方选择「仅音频」。"}`,
                `Reading text aloud needs main subtitles in the language spoken: these are in ${languageNames(found.languages)}, and this episode speaks ${languageName(heard)}. Put ${languageName(heard)} subtitles here; these can go under "Secondary subtitles" below, to be shown while labeling.${state.purpose ? "" : ' If you only want the sound, choose "Sound only" at the top.'}`,
              )}
            </Note>
          )}
          {/* Allowed for sound only, but said once more for this file: there is no way to add the text later. */}
          {!text && !!found?.languages?.length && !found.languages.includes(heard) && (
            <Note warn>
              {tr(
                `当前主字幕为${languageNames(found.languages)}，与本集说话语言（${languageName(heard)}）不一致，使用该字幕切分将无法导出台词文本。如有${languageName(heard)}字幕，建议作为主字幕使用，并将当前文件填入下方「辅助字幕」。`,
                `These main subtitles are in ${languageNames(found.languages)}, and this episode speaks ${languageName(heard)}: cut from them, this episode can never give the text. If you have ${languageName(heard)} subtitles, use them as the main subtitles and put these under "Secondary subtitles" below.`,
              )}
            </Note>
          )}
        </Section>
        <Section title={tr("辅助字幕", "Secondary subtitles")} aside={tr("可选", "optional")}>
          {!several && (
            <div className="flex flex-wrap items-center gap-1.5">
              <PathInput
                className="min-w-[200px] flex-1"
                kind="subtitles"
                value={displaySubtitles}
                onChange={setDisplaySubtitles}
                placeholder={tr("辅助字幕文件路径", "Path to the secondary subtitles")}
                toast={toast}
              />
              <Button type="button" variant="outline" onClick={() => setFinderRole("display")}>
                <SearchIcon className="mr-1 size-4" />
                {tr("自动查找", "Auto-find")}
              </Button>
            </div>
          )}
          <Note>
            {tr(
              "通常为译文字幕，标注时显示在台词下方辅助理解，不影响切分与识别，也不会导出。",
              "Secondary subtitles are another subtitle file you can read, usually a translation. While labeling they are shown in small gray type under each line, so you know what is being said. They are only for you: they change nothing in how lines are cut or who the machine thinks is speaking, and they are not exported.",
            )}
          </Note>
          {several ? (
            <Note>
              {tr(
                "批量导入时请在上方填写辅助字幕所在文件夹。",
                "When adding several episodes, give their folder above.",
              )}
            </Note>
          ) : (
            <DisplayNote path={displaySubtitles} spoken={heard} />
          )}
        </Section>
        <Section
          title={tr("字幕偏移（秒）", "Subtitle offset (seconds)")}
          aside={tr("可选", "optional")}
        >
          <Input
            className="max-w-[140px]"
            value={offset}
            onChange={(e) => setOffset(e.target.value)}
            placeholder={tr("留空自动检测", "Auto-measure")}
          />
          <Note>
            {several
              ? tr(
                  "字幕与音频的时间差（秒）。默认留空逐集自动检测；手动填写则应用于本次所有剧集。",
                  "How many seconds to add to the subtitle times so they line up with the sound. Left empty, each episode is measured on its own. Filled in, every episode uses this value.",
                )
              : tr(
                  "字幕与音频的时间差（秒）。默认留空自动检测；仅在已知准确数值时手动填写。",
                  "How many seconds to add to the subtitle times so they line up with the sound. Left empty, it is measured automatically; fill it in only when you already know the exact offset.",
                )}
          </Note>
        </Section>
        {!several && (
          <Section title={tr("集名", "Episode name")} aside={tr("可选", "optional")}>
            <Input
              className="max-w-[240px]"
              value={name}
              onChange={(e) => setName(e.target.value)}
              placeholder={tr(`自动：${nextName}`, `Automatic: ${nextName}`)}
            />
            {badName ? (
              <Note warn>
                {tr(
                  "仅支持英文字母、数字、下划线和连字符，且须以字母或数字开头。",
                  "Use only English letters, digits, underscores and hyphens, starting with a letter or digit.",
                )}
              </Note>
            ) : takenName ? (
              <Note warn>{tr("该集名已存在。", "An episode already has this name")}</Note>
            ) : (
              <Note>
                {tr(
                  "用于剧集列表与导出文件名。同一工作区包含多部动画或多季时，建议命名为如 usagi-s1-ep01 以便区分。",
                  "Shown in the list and used in exported file names. When one workspace holds several anime or seasons, a name like usagi-s1-ep01 keeps them apart.",
                )}
              </Note>
            )}
          </Section>
        )}
        <Note>
          {withKeys(
            tr(
              "点击「浏览…」选择文件，或直接粘贴完整路径（Windows 可按住 [Shift] 右键文件并选择「复制文件地址」）。",
              'Press "Browse…" to pick each file, or paste its full path into the box. On Windows, hold [Shift], right-click the file, and choose "Copy as path".',
            ),
          )}
        </Note>
        {estimateNote && <Note>{estimateNote}</Note>}
        <div>
          <Button
            type="submit"
            disabled={
              busy ||
              wrongLanguage ||
              (!!found?.styles && chosen.size === 0) ||
              (several
                ? ticked.length === 0
                : running ||
                  !video.trim() ||
                  !subtitles.trim() ||
                  (separation === "file" && !vocals.trim()) ||
                  badName ||
                  takenName)
            }
          >
            {several
              ? running
                ? tr(
                    `加入队列（${ticked.length} 集）`,
                    `Queue ${many(ticked.length, "more episode")}`,
                  )
                : tr(`开始导入（${ticked.length} 集）`, `Start, ${many(ticked.length, "episode")}`)
              : tr("开始导入", "Start")}
          </Button>
        </div>
        <AddCommand
          commands={(() => {
            const build = (
              vid: string,
              sub: string,
              disp: string,
              voc: string,
              epName: string,
              customStyles: string[] | null,
            ) => {
              const parts = [
                "uv run avoc add",
                quoteArg(state.workspace),
                vid.trim() ? quoteArg(vid) : "<video>",
                "--subs",
                sub.trim() ? quoteArg(sub) : "<subtitles>",
              ];
              if (disp.trim()) parts.push("--display-subs", quoteArg(disp));
              if (separation === "skip") parts.push("--skip-separation");
              else if (separation === "file" && voc.trim()) {
                parts.push("--vocals", quoteArg(voc));
                if (moveVocals) parts.push("--move-vocals");
              }
              if (spoken) parts.push("--spoken", spoken);
              if (offset.trim()) parts.push("--offset", offset.trim());
              if (customStyles && customStyles.length > 0) {
                parts.push("--styles", quoteArg(customStyles.join(",")));
              }
              if (epName.trim()) parts.push("--name", epName.trim());
              return parts.join(" ");
            };
            const currentStyles = found?.styles
              ? found.styles.map((s) => s.name).filter((n) => chosen.has(n))
              : null;
            const starting = read?.picked
              ? startingStyles(read.picked, read.style_languages ?? {}, heard, text)
              : [];
            const stylesChanged =
              currentStyles !== null &&
              (currentStyles.length !== starting.length || !starting.every((s) => chosen.has(s)));
            const styleArg = stylesChanged ? currentStyles : null;
            if (several) {
              if (ticked.length === 0) {
                return [build("", "", "", "", `${prefix.trim() || "ep"}01`, styleArg)];
              }
              return ticked.map((r) =>
                build(
                  r.video ?? "",
                  r.subtitles ?? "",
                  r.display ?? "",
                  r.vocals ?? "",
                  r.name,
                  styleArg,
                ),
              );
            }
            return [build(video, subtitles, displaySubtitles, vocals, name, styleArg)];
          })()}
          separateCommand={
            several
              ? `uv run avoc separate ${folders.videos.trim() ? quoteArg(folders.videos) : "<videos-folder>"}${spoken ? ` --spoken ${spoken}` : ""}`
              : undefined
          }
        />
      </form>
      <SubtitleFinderDialog
        open={finderRole !== null}
        onClose={() => setFinderRole(null)}
        role={finderRole ?? "main"}
        video={localTarget}
        batch={several}
        neededEpisodes={several ? neededEpisodes : undefined}
        initialLocal={localSubs}
        onPicked={(path, pickedRole) => {
          if (several) {
            if (pickedRole === "display")
              setFolders((prev) => ({ ...prev, display_subtitles: path }));
            else setFolders((prev) => ({ ...prev, subtitles: path }));
          } else if (pickedRole === "display") {
            setDisplaySubtitles(path);
          } else {
            setSubtitles(path);
          }
        }}
        onKeysChanged={(nextKeys) => {
          setLocalAnswer((prev) =>
            prev ? { ...prev, found: { ...prev.found, keys: nextKeys } } : prev,
          );
        }}
        toast={toast}
      />
    </div>
  );
}

export function AddDialog({ onClose, ...props }: AddEpisodeProps & { onClose: () => void }) {
  return (
    <Dialog open onOpenChange={(open) => !open && onClose()}>
      <DialogContent className="max-h-[90vh] overflow-y-auto sm:max-w-[860px]">
        <DialogHeader>
          <DialogTitle>{tr("导入剧集", "Add an episode")}</DialogTitle>
        </DialogHeader>
        <AddEpisode {...props} />
      </DialogContent>
    </Dialog>
  );
}

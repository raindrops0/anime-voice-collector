import { useExportJob } from "../useExportJob";
import { useEffect, useMemo, useRef, useState } from "react";
import { call, type ExportPreview, type ExportResult, type ExportViz, type Summary } from "../api";
import { cn } from "cn";
import { Button } from "@/components/ui/button";
import { Checkbox } from "@/components/ui/checkbox";
import { NativeSelect, NativeSelectOption } from "@/components/ui/native-select";
import { Avatar } from "../components/Avatar";
import { ConfidenceChart, ExportVisuals } from "../components/ExportCharts";
import { Note } from "../components/Notes";
import { Choice } from "../components/Choice";
import { PathInput } from "../components/PathInput";
import { RoleName } from "../components/RoleName";
import { Section } from "../components/Section";
import { Tip } from "../components/Tip";
import { pct, stamp } from "../format";
import { languageName, lines, many, SPOKEN, tr } from "../language";
import { needsText } from "../purpose";
import type { Toast } from "../toast";

/* ───────────── Export ───────────── */

/* For each episode: the language spoken, and whether its main subtitles give the text in that language. */
function SpokenTexts({
  state,
  setState,
  toast,
}: {
  state: Summary;
  setState: (s: Summary) => void;
  toast: Toast;
}) {
  const [busy, setBusy] = useState<string | null>(null);
  const send = async (episode: string, url: string, body: object, done: string) => {
    setBusy(episode);
    try {
      setState(await call<Summary>(url, body));
      toast(done);
      return true;
    } catch (e) {
      toast((e as Error).message, true);
      return false;
    } finally {
      setBusy(null);
    }
  };
  const speak = (episode: string, language: string) =>
    send(
      episode,
      "/api/spoken-language",
      { episode, language },
      tr(
        `${episode} 改成说${languageName(language)}`,
        `${episode} now speaks ${languageName(language)}`,
      ),
    );
  return (
    /* One grid for all episodes, so the boxes line up however long the episode names are. */
    <div className="mt-2 grid grid-cols-[max-content_auto_minmax(0,1fr)] items-center gap-x-2 gap-y-1.5 text-[13px]">
      {state.episodes.map((e) => {
        const s = e.spoken;
        return (
          <div className="contents" key={e.name}>
            <span className="whitespace-nowrap text-muted-foreground tabular-nums">{e.name}</span>
            <Tip
              text={
                s.assumed
                  ? tr(
                      "视频音轨没标语言，按日语算。不对就改",
                      "The audio track has no language tag, so Japanese is taken. Change it if wrong",
                    )
                  : tr("这一集说的语言", "The language spoken in this episode")
              }
            >
              <NativeSelect
                value={s.language}
                disabled={busy !== null}
                onChange={(event) => speak(e.name, event.target.value)}
              >
                {SPOKEN.map((code) => (
                  <NativeSelectOption key={code} value={code}>
                    {languageName(code)}
                    {code === s.language && s.assumed ? tr("（猜的）", " (assumed)") : ""}
                  </NativeSelectOption>
                ))}
              </NativeSelect>
            </Tip>
            <span className="min-w-0">
              {s.source === "cut" ? (
                <span className="text-muted-foreground tabular-nums">
                  {tr("文字取自主字幕", "text from the main subtitles")}
                </span>
              ) : (
                <span className="text-warning">{s.problem}</span>
              )}
              {s.blocked > 0 && s.source && (
                <span className="text-muted-foreground tabular-nums">
                  {" · "}
                  {tr(`${s.blocked} 句对不上台词`, `${lines(s.blocked)} without matching text`)}
                </span>
              )}
            </span>
          </div>
        );
      })}
    </div>
  );
}
type Form = "gpt-sovits" | "fish-speech" | "jsonl" | "folder";
type SampleRateChoice = "orig" | "44100" | "32000" | "24000";

export function ExportView({
  state,
  setState,
  toast,
}: {
  state: Summary;
  setState: (s: Summary) => void;
  toast: Toast;
}) {
  const trainable = state.roles.filter((r) => r.confirmed > 0);
  /* The target characters start ticked: they are who the person is collecting. */
  const [ticked, setPicked] = useState(
    () => new Set(trainable.filter((r) => r.target).map((r) => r.name)),
  );
  /* Only names still on the list: a character ticked here may have been renamed or merged since. */
  const picked = new Set(trainable.map((r) => r.name).filter((n) => ticked.has(n)));
  /* What the voices are for was chosen at the start and is only shown here. Voices collected with their text can
     still be exported as sound only; voices collected as sound only have no text to export. */
  const soundOnly = !needsText();
  const [form, setForm] = useState<Form>(soundOnly ? "folder" : "gpt-sovits");
  const [sampleRate, setSampleRate] = useState<SampleRateChoice>("orig");
  const [includeAuto, setIncludeAuto] = useState(false);
  const autoFloor = state.model.auto_confidence;
  const [cutoff, setCutoff] = useState<number>(0.99);
  const [liveCutoff, setLiveCutoff] = useState<number>(0.99);
  const [preview, setPreview] = useState<ExportPreview | null>(null);
  const [viz, setViz] = useState<ExportViz | null>(null);
  const [out, setOut] = useState(state.export_folder);
  const minPurity = includeAuto && cutoff > autoFloor + 1e-4 ? cutoff : null;
  const targetRate = sampleRate === "orig" ? null : Number(sampleRate);
  const roleKey = [...picked].sort().join("\0");
  useEffect(() => {
    const roles = roleKey ? roleKey.split("\0") : [];
    if (roles.length === 0) {
      setPreview(null);
      return;
    }
    let stale = false;
    call<ExportPreview>("/api/export-preview", {
      roles,
      include_auto: includeAuto,
      min_purity: minPurity,
      form,
    })
      .then((res) => {
        if (!stale) setPreview(res);
      })
      .catch(() => {
        if (!stale) setPreview(null);
      });
    return () => {
      stale = true;
    };
  }, [roleKey, includeAuto, minPurity, form, state.revision]);
  useEffect(() => {
    const roles = roleKey ? roleKey.split("\0") : [];
    if (roles.length === 0) {
      setViz(null);
      return;
    }
    let stale = false;
    call<ExportViz>("/api/export-viz", { roles })
      .then((res) => {
        if (!stale) setViz(res);
      })
      .catch(() => {
        if (!stale) setViz(null);
      });
    return () => {
      stale = true;
    };
  }, [roleKey, state.revision]);
  /* Live summary computed from viz.candidates so dragging the confidence cutoff updates at 60 fps. */
  const liveSummary = useMemo(() => {
    if (!viz) return null;
    const confirmed = viz.roles.reduce((a, r) => a + r.confirmed, 0);
    const confirmedSec = viz.roles.reduce((a, r) => a + r.confirmed_seconds, 0);
    let auto = 0;
    let autoSec = 0;
    let expectedFp = 0;
    const autoByRole: Record<string, number> = {};
    for (const r of viz.roles) autoByRole[r.name] = 0;
    for (const c of viz.candidates) {
      if (c.p >= liveCutoff) {
        auto += 1;
        autoSec += c.d;
        expectedFp += Math.max(0, 1 - c.p);
        const name = viz.roles[c.r]?.name;
        if (name) autoByRole[name] = (autoByRole[name] ?? 0) + 1;
      }
    }
    return { confirmed, confirmedSec, auto, autoSec, expectedFp, autoByRole };
  }, [viz, liveCutoff]);
  const presetValue =
    Math.abs(liveCutoff - 0.995) < 1e-4
      ? "0.995"
      : Math.abs(liveCutoff - 0.99) < 1e-4
        ? "0.99"
        : Math.abs(liveCutoff - 0.97) < 1e-4
          ? "0.97"
          : liveCutoff <= autoFloor + 1e-4
            ? "all"
            : "custom";
  const applyPreset = (v: string) => {
    const next = v === "all" ? autoFloor : Number(v);
    if (!Number.isFinite(next)) return;
    setLiveCutoff(next);
    setCutoff(next);
  };
  /* The default folder now in the box. After an export it moves on to the next free one, unless the person typed
     or picked their own. */
  const [suggested, setSuggested] = useState(state.export_folder);
  const [result, setResult] = useState<ExportResult | null>(null);
  /* The result appears below the button, often off screen; bring it into view. */
  const resultBox = useRef<HTMLDivElement>(null);
  useEffect(() => {
    if (result) resultBox.current?.scrollIntoView({ block: "nearest", behavior: "smooth" });
  }, [result]);
  const toggle = (name: string) => {
    const next = new Set(picked);
    if (next.has(name)) next.delete(name);
    else next.add(name);
    setPicked(next);
  };
  const job = useExportJob(
    state.workspace,
    (done) => {
      setResult(done);
      if (out === suggested) {
        setOut(done.next);
        setSuggested(done.next);
      }
    },
    (message) => toast(message, true),
  );
  const busy = job.busy;
  const run = async () => {
    setResult(null);
    try {
      await job.start(
        {
          roles: [...picked],
          include_auto: includeAuto,
          min_purity: minPurity,
          form,
          sample_rate: targetRate,
          out,
        },
        state.revision,
      );
    } catch (e) {
      toast((e as Error).message, true);
    }
  };
  const forms: [Form, string][] = [
    ["folder", tr("仅音频（RVC 等）", "Sound only (RVC and such)")],
    ["gpt-sovits", tr("GPT-SoVITS（train.list）", "GPT-SoVITS (train.list)")],
    ["fish-speech", tr("Fish Speech（.lab）", "Fish Speech (.lab)")],
    ["jsonl", tr("通用 JSONL（CosyVoice / F5-TTS）", "JSONL (CosyVoice / F5-TTS / HF)")],
  ];
  const sampleRates: [SampleRateChoice, string][] = [
    ["orig", tr("保持原片采样率", "Keep original")],
    ["44100", "44.1 kHz"],
    ["32000", "32 kHz"],
    ["24000", "24 kHz"],
  ];
  return (
    <div className="mx-auto flex max-w-[960px] flex-col gap-6 pt-3 pb-10">
      <div className="flex flex-col gap-1 pt-3">
        <h2 className="text-lg font-semibold">{tr("导出训练数据", "Export training data")}</h2>
        <span className="text-[13px] text-muted-foreground">
          {tr(
            "每个角色一个文件夹：只有人声，音质和原片一样，音量统一",
            "One folder per character: voice only, the same quality as the video, even loudness",
          )}
        </span>
      </div>
      <Section title={tr("导出哪些角色", "Characters to export")}>
        <div className="grid grid-cols-[repeat(auto-fill,minmax(210px,1fr))] gap-1.5">
          {trainable.map((r) => (
            <label
              key={r.name}
              className={cn(
                "flex cursor-pointer items-center gap-2 rounded-lg border bg-card px-2.5 py-1.5 transition-colors hover:border-primary/40",
                picked.has(r.name) && "border-primary/40 bg-accent",
              )}
            >
              <Checkbox checked={picked.has(r.name)} onCheckedChange={() => toggle(r.name)} />
              <Avatar role={r} name={r.name} size="md" />
              <RoleName role={r} name={r.name} />
              <span className="ml-auto text-[11px] text-muted-foreground tabular-nums">
                {lines(r.confirmed)}
                {includeAuto
                  ? (() => {
                      const autoCount =
                        liveSummary?.autoByRole[r.name] ??
                        preview?.by_role[r.name]?.auto ??
                        r.predicted;
                      return autoCount ? ` + ${autoCount}` : "";
                    })()
                  : ""}
              </span>
            </label>
          ))}
        </div>
      </Section>
      <Section title={tr("包括哪些台词", "Lines to include")}>
        <Choice
          value={includeAuto ? "auto" : "confirmed"}
          options={[
            ["confirmed", tr("仅人工已确认", "Only confirmed by you")],
            ["auto", tr("包含模型高置信度预测", "Plus the machine's confident ones")],
          ]}
          onPick={(v) => setIncludeAuto(v === "auto")}
        />
        {includeAuto && (
          <div className="mt-2 flex flex-col gap-2">
            <Choice
              value={presetValue}
              options={[
                ["0.995", tr("极致纯净 99.5%", "Strict 99.5%")],
                ["0.99", tr("均衡 99%", "Balanced 99%")],
                ["0.97", tr("高召回 97%", "High recall 97%")],
                [
                  "all",
                  tr(
                    `全部高置信（≥${pct(state.model.auto_confidence)}）`,
                    `All confident (≥${pct(state.model.auto_confidence)})`,
                  ),
                ],
              ]}
              onPick={applyPreset}
            />
            {viz && viz.candidates.length > 0 && (
              <ConfidenceChart
                viz={viz}
                cutoff={liveCutoff}
                onCutoffChange={setLiveCutoff}
                onCutoffCommit={(next) => {
                  setLiveCutoff(next);
                  setCutoff(next);
                }}
              />
            )}
          </div>
        )}
        <Note>
          {includeAuto
            ? liveSummary || preview
              ? (() => {
                  const confirmed = liveSummary ? liveSummary.confirmed : (preview?.confirmed ?? 0);
                  const auto = liveSummary ? liveSummary.auto : (preview?.auto ?? 0);
                  const totalSec = liveSummary
                    ? liveSummary.confirmedSec + liveSummary.autoSec
                    : (preview?.confirmed_seconds ?? 0) + (preview?.auto_seconds ?? 0);
                  const expectedFp = liveSummary
                    ? liveSummary.expectedFp
                    : (preview?.expected_fp ?? 0);
                  const totalLines = confirmed + auto;
                  const totalMin = Math.round(totalSec / 6) / 10;
                  const fpText = expectedFp < 0.1 && auto > 0 ? "< 0.1" : expectedFp.toFixed(1);
                  const cutLabel =
                    liveCutoff >= 0.99
                      ? `${(liveCutoff * 100).toFixed(1)}%`
                      : `${Math.round(liveCutoff * 100)}%`;
                  const cutText = tr(`，实际门槛 ≥ ${cutLabel}`, `, cutoff ≥ ${cutLabel}`);
                  return tr(
                    `基于校准后概率筛选：预计导出 ${totalLines} 句（约 ${totalMin} 分钟），其中模型预测 ${auto} 句，预计误收约 ${fpText} 句${cutText}。`,
                    `Filtered by calibrated probabilities: about ${lines(totalLines)} (${totalMin} min) to export, including ${lines(auto)} predicted by the machine, ~${fpText} expected wrong${cutText}.`,
                  );
                })()
              : tr(
                  `按校准后概率控制自动导出风险；不设纯度上限时使用默认门槛 ${pct(state.model.auto_confidence)}。`,
                  `Controls auto-export risk using calibrated probabilities; without a purity target, uses the ${pct(state.model.auto_confidence)} floor.`,
                )
            : tr(
                "最干净。数据量不足时再考虑加入模型高置信度预测。",
                "The cleanest. Add the machine's confident ones only if you don't have enough.",
              )}
        </Note>
      </Section>
      {viz && viz.roles.length > 0 && (
        <Section title={tr("数据集可视化概览", "Dataset visual overview")}>
          <ExportVisuals viz={viz} includeAuto={includeAuto} cutoff={liveCutoff} />
        </Section>
      )}
      <Section title={tr("格式", "Format")}>
        {soundOnly ? (
          <>
            <div className="text-sm font-medium">{forms[0][1]}</div>
            <Note>
              {tr(
                "创建工作区时选定的用途为「仅音频」，未收集台词文本，因此仅支持此格式；暂不支持中途更改用途。",
                'The purpose chosen at the start is "Sound only", so no text was collected and this is the only format. Switching midway is not supported yet.',
              )}
            </Note>
          </>
        ) : (
          <>
            <Choice value={form} options={forms} onPick={setForm} />
            <Note>
              {form === "folder"
                ? tr(
                    "仅导出音频（不含文本），适用于 RVC 等模型；工作区的「朗读文字」用途保持不变。",
                    'Sound only, no text, for RVC and such. The purpose chosen at the start, "Read text aloud", stays as it is.',
                  )
                : form === "fish-speech"
                  ? tr(
                      "在每条 wav 音频旁写入同名 .lab 原声文本文件，可直接用于 Fish Speech / OpenAudio 训练。",
                      "Writes a sibling .lab text file beside each wav, ready for Fish Speech / OpenAudio training.",
                    )
                  : form === "jsonl"
                    ? tr(
                        "在导出根目录生成 metadata.jsonl（含相对路径、说话人、语种、文本与时长），适用于 CosyVoice、F5-TTS 与 Hugging Face 数据集。",
                        "Writes metadata.jsonl with relative paths, speaker, language, text, and duration for CosyVoice, F5-TTS, and Hugging Face datasets.",
                      )
                    : tr(
                        "生成 GPT-SoVITS 的 train.list，连同每句台词的原声语言文本一起导出。没有文本的台词导不出来，标注时已经标出。",
                        "Writes GPT-SoVITS train.list with each line's text in the original language. Lines without that text cannot be exported; they are marked while labeling.",
                      )}
            </Note>
          </>
        )}
      </Section>
      <Section title={tr("采样率", "Sample rate")}>
        <Choice value={sampleRate} options={sampleRates} onPick={setSampleRate} />
        <Note>
          {tr(
            "仅向下重采样，绝不伪造高频；原片低于所选采样率时自动保持原采样率。",
            "Downsamples only and never upsamples; if the source audio is already lower, its original rate is kept.",
          )}
        </Note>
      </Section>
      {form !== "folder" && (
        <Section title={tr("台词文字", "Text of each line")}>
          <Note>
            {tr(
              "每句要配上角色说出口的原话，也就是这一集说的语言（一般是日语）。文字取自切台词用的主字幕，所以主字幕得是这种语言；用译文切的集只能导出声音。找不到原话的台词不导出，原因写在导出目录的 rejected.tsv 里。",
              "Each line needs the words the character actually said, in the language the episode speaks (usually Japanese). It comes from the main subtitles the lines were cut from, so they must be in that language; an episode cut from a translation can only be exported as sound. Lines without their words are not exported; the reasons are in rejected.tsv in the export folder.",
            )}
          </Note>
          <SpokenTexts state={state} setState={setState} toast={toast} />
        </Section>
      )}
      {state.demo ? (
        <Note>
          {tr(
            "这是在线试用，不能导出文件。装到自己电脑上就能导出。",
            "This is the online demo, so it does not export files. Install avoc on your computer to export.",
          )}
        </Note>
      ) : (
        <Section title={tr("输出到", "Output folder")}>
          <PathInput kind="folder" value={out} onChange={setOut} toast={toast} />
          <Note>
            {tr(
              "相对路径从启动 avoc 的目录算起。",
              "A relative path starts from the folder you launched avoc in.",
            )}
          </Note>
        </Section>
      )}
      {preview && preview.confirmed + preview.auto > 0 && (
        <Section title={tr("导出前体检", "Dataset check")}>
          <div className="flex flex-col gap-2 rounded-xl border bg-card px-3.5 py-2.5 text-[13px]">
            <div className="flex flex-wrap gap-x-4 gap-y-1 text-muted-foreground tabular-nums">
              <span>
                {tr(
                  `中位时长 ${preview.qa.median_seconds} 秒（${preview.qa.min_seconds}–${preview.qa.max_seconds} 秒）`,
                  `Median ${preview.qa.median_seconds} s (${preview.qa.min_seconds}–${preview.qa.max_seconds} s)`,
                )}
              </span>
              {preview.qa.short_under_1_5s > 0 && (
                <span>
                  {tr(
                    `短于 1.5 秒：${preview.qa.short_under_1_5s} 句`,
                    `Under 1.5 s: ${preview.qa.short_under_1_5s}`,
                  )}
                </span>
              )}
              {preview.qa.long_over_12s > 0 && (
                <span>
                  {tr(
                    `长于 12 秒：${preview.qa.long_over_12s} 句`,
                    `Over 12 s: ${preview.qa.long_over_12s}`,
                  )}
                </span>
              )}
              {form !== "folder" && preview.qa.missing_text > 0 && (
                <span className="text-warning">
                  {tr(
                    `缺原声文本（将跳过）：${preview.qa.missing_text} 句`,
                    `Missing spoken text (skipped): ${preview.qa.missing_text}`,
                  )}
                </span>
              )}
            </div>
            {preview.qa.outliers.length === 0 ? (
              <div className="text-xs text-success">
                {tr(
                  "声纹一致性体检通过：未发现明显离群句。",
                  "Voiceprint check passed: no obvious speaker outliers found.",
                )}
              </div>
            ) : (
              <div className="flex flex-col gap-1">
                <div className="text-xs font-medium text-warning">
                  {tr(
                    `发现 ${preview.qa.outliers.length} 句疑似声纹离群（可能标错角色或含强杂音，建议导出前复核）：`,
                    `Found ${preview.qa.outliers.length} voiceprint outlier(s) (possible mislabel or heavy noise; review before training):`,
                  )}
                </div>
                <div className="flex max-h-[140px] flex-col gap-0.5 overflow-y-auto text-xs">
                  {preview.qa.outliers.map((o) => (
                    <div
                      key={o.id}
                      className="flex items-center gap-2 rounded bg-warning/10 px-2 py-1 tabular-nums"
                    >
                      <span className="font-medium">{o.role}</span>
                      <span className="text-muted-foreground">
                        {o.episode} {stamp(o.start)}
                      </span>
                      <span className="text-warning">
                        {tr(`相似度 ${o.similarity}`, `sim ${o.similarity}`)}
                      </span>
                      <span className="min-w-0 truncate text-muted-foreground">
                        {o.text || tr("（无文本）", "(no text)")}
                      </span>
                    </div>
                  ))}
                </div>
              </div>
            )}
          </div>
        </Section>
      )}
      <div className="flex gap-2">
        <Button disabled={busy || picked.size === 0 || state.demo} onClick={run}>
          {busy
            ? tr("正在导出…", "Exporting…")
            : tr(`导出 ${picked.size} 个角色`, `Export ${many(picked.size, "character")}`)}
        </Button>
        {job.hasJob && (
          <Button
            variant="outline"
            onClick={() =>
              (busy ? job.cancel() : job.resume()).catch((e: Error) => toast(e.message, true))
            }
          >
            {busy ? tr("停止导出", "Stop export") : tr("接着导出", "Resume export")}
          </Button>
        )}
      </div>
      {result && (
        <div className="rounded-xl bg-success/10 px-3.5 py-3" ref={resultBox}>
          <b>{tr("导出好了：", "Exported: ")}</b>
          {tr(
            `${result.files} 个文件，共 ${Math.round(result.total_sec / 6) / 10} 分钟`,
            `${many(result.files, "file")}, ${Math.round(result.total_sec / 6) / 10} minutes in total`,
          )}
          <br />
          {Object.keys(result.rejected || {}).length > 0 && (
            <span>
              {tr("没导出：", "Not exported: ")}
              {Object.entries(result.rejected)
                .map(([why, n]) => tr(`${why} ${n} 条`, `${why} (${n})`))
                .join(tr("，", ", "))}
              {tr("。明细见 rejected.tsv", ". Details in rejected.tsv")}
              <br />
            </span>
          )}
          <span className="flex flex-wrap items-center gap-2 text-xs text-muted-foreground">
            {result.out}
            <Button
              variant="outline"
              size="sm"
              onClick={() =>
                call("/api/show-folder", { path: result.out }).catch((e: Error) =>
                  toast(e.message, true),
                )
              }
            >
              {tr("打开文件夹", "Open the folder")}
            </Button>
          </span>
        </div>
      )}
    </div>
  );
}

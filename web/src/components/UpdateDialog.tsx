import {
  ArrowUpCircleIcon,
  CheckIcon,
  CopyIcon,
  ExternalLinkIcon,
  RefreshCwIcon,
} from "lucide-react";
import { useEffect, useState } from "react";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Checkbox } from "@/components/ui/checkbox";
import { Input } from "@/components/ui/input";
import { Popover, PopoverContent, PopoverTitle, PopoverTrigger } from "@/components/ui/popover";
import { Progress } from "@/components/ui/progress";
import { Spinner } from "@/components/ui/spinner";
import type { UpdateStatus } from "../api";
import { call } from "../api";
import { currentLanguage, tr } from "../language";
import { Tip } from "./Tip";

interface UpdateDialogProps {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  status: UpdateStatus | null;
  onChange: (next: UpdateStatus) => void;
}

function formatMb(bytes: number): string {
  if (!bytes || bytes <= 0) return "";
  return `${(bytes / (1024 * 1024)).toFixed(1)} MB`;
}

function mirrorModeOf(mirror: string): "auto" | "direct" | "custom" {
  if (mirror === "auto") return "auto";
  if (mirror === "direct" || !mirror) return "direct";
  return "custom";
}

export function UpdateDialog({ open, onOpenChange, status, onChange }: UpdateDialogProps) {
  const mirror = status?.mirror ?? "auto";
  const [customMirror, setCustomMirror] = useState(mirrorModeOf(mirror) === "custom" ? mirror : "");
  const [mirrorChoice, setMirrorChoice] = useState<"auto" | "direct" | "custom">(
    mirrorModeOf(mirror),
  );
  const [saving, setSaving] = useState(false);
  const [localError, setLocalError] = useState<string | null>(null);
  const [copied, setCopied] = useState(false);
  const [reconnecting, setReconnecting] = useState(status?.phase === "applying");

  useEffect(() => {
    if (!open || !status) return;
    const mode = mirrorModeOf(status.mirror);
    setMirrorChoice(mode);
    setCustomMirror(mode === "custom" ? status.mirror : "");
    setLocalError(null);
  }, [open, status]);

  const activePhase =
    status?.phase === "checking" ||
    status?.phase === "downloading" ||
    status?.phase === "verifying" ||
    status?.phase === "applying";

  // Poll /api/workspace once the server enters "applying" and reload automatically when it returns.
  useEffect(() => {
    if (status?.phase !== "applying" && !reconnecting) return;
    let alive = true;
    const timer = window.setInterval(async () => {
      try {
        const res = await fetch("/api/workspace", { cache: "no-store" });
        if (!res.ok) return;
        const data = (await res.json()) as { version?: string };
        if (alive && data.version && data.version !== status?.current_version) {
          window.location.reload();
        }
      } catch {
        // Server is restarting; keep waiting.
      }
    }, 1500);
    return () => {
      alive = false;
      window.clearInterval(timer);
    };
  }, [status?.phase, status?.current_version, reconnecting]);

  const postSettings = async (body: Record<string, unknown>) => {
    setSaving(true);
    setLocalError(null);
    try {
      const next = await call<UpdateStatus>("/api/update/settings", {
        method: "POST",
        body: JSON.stringify(body),
      });
      onChange(next);
    } catch (err) {
      setLocalError(err instanceof Error ? err.message : String(err));
    } finally {
      setSaving(false);
    }
  };

  const handleCheck = async () => {
    setSaving(true);
    setLocalError(null);
    try {
      const next = await call<UpdateStatus>("/api/update/check", { method: "POST" });
      onChange(next);
    } catch (err) {
      setLocalError(err instanceof Error ? err.message : String(err));
    } finally {
      setSaving(false);
    }
  };

  const handleInstall = async () => {
    setSaving(true);
    setLocalError(null);
    try {
      const next = await call<UpdateStatus>("/api/update/install", { method: "POST" });
      onChange(next);
      if (next.phase === "applying") setReconnecting(true);
    } catch (err) {
      setLocalError(err instanceof Error ? err.message : String(err));
    } finally {
      setSaving(false);
    }
  };

  const handleCopyGit = async () => {
    try {
      await navigator.clipboard.writeText("git pull && uv sync --locked");
      setCopied(true);
      window.setTimeout(() => setCopied(false), 1800);
    } catch {
      // Ignore clipboard failures in restricted contexts.
    }
  };

  const latest = status?.latest ?? null;
  const hasNew = Boolean(
    status && status.available && latest && latest.version !== status.skipped_version,
  );
  const tipText = hasNew
    ? tr(
        `发现新版本 v${latest?.version}，点击查看或更新`,
        `New version v${latest?.version} available. Click to view or update`,
      )
    : tr(
        `版本与更新（当前 v${status?.current_version ?? ""}）`,
        `Updates (current v${status?.current_version ?? ""})`,
      );
  const notes = latest
    ? currentLanguage() === "zh"
      ? latest.notes_zh || latest.notes_en
      : latest.notes_en || latest.notes_zh
    : "";
  const isSkipped = Boolean(latest && status?.skipped_version === latest.version);
  const modeLabel =
    status?.install_mode === "portable"
      ? tr("Windows 绿色版", "Windows zip")
      : status?.install_mode === "git"
        ? tr("Git 仓库", "Git checkout")
        : tr("自定义安装", "Custom install");

  return (
    <Popover
      open={open}
      onOpenChange={(next) => {
        if (!next && reconnecting) return;
        onOpenChange(next);
      }}
    >
      <Tip text={tipText}>
        {hasNew ? (
          <PopoverTrigger
            render={
              <Button
                variant="outline"
                size="sm"
                className="flex-none border-primary/40 bg-primary/10 text-primary hover:bg-primary/15"
              />
            }
          >
            <ArrowUpCircleIcon />
            <span>v{latest?.version}</span>
          </PopoverTrigger>
        ) : (
          <PopoverTrigger
            render={
              <Button variant="ghost" size="icon-sm" className="flex-none" aria-label={tipText} />
            }
          >
            <ArrowUpCircleIcon />
          </PopoverTrigger>
        )}
      </Tip>
      <PopoverContent
        side="bottom"
        align="end"
        sideOffset={6}
        finalFocus={false}
        className="flex max-h-[min(82vh,var(--available-height))] w-[min(32rem,calc(100vw-2rem))] flex-col overflow-hidden"
      >
        <div className="border-b px-4 py-2.5">
          <PopoverTitle className="flex items-center gap-2">
            <ArrowUpCircleIcon className="size-4" />
            {tr("版本与更新", "Updates")}
          </PopoverTitle>
        </div>

        {!status ? (
          <div className="flex items-center justify-center py-8">
            <Spinner className="size-5" />
          </div>
        ) : (
          <div className="min-h-0 flex-1 space-y-4 overflow-y-auto p-4 text-sm">
            <div className="flex items-center justify-between gap-2 rounded-lg border bg-muted/40 px-3 py-2">
              <div className="flex flex-wrap items-center gap-2">
                <span className="font-medium">v{status.current_version}</span>
                <Badge variant="secondary">{modeLabel}</Badge>
              </div>
              <Button
                variant="outline"
                size="sm"
                disabled={saving || activePhase}
                onClick={handleCheck}
              >
                {status.phase === "checking" ? <Spinner /> : <RefreshCwIcon className="size-3.5" />}
                {tr("检查更新", "Check now")}
              </Button>
            </div>

            {status.available && latest ? (
              <div className="space-y-3 rounded-lg border p-3">
                <div className="flex flex-wrap items-center justify-between gap-2">
                  <div className="flex items-center gap-2">
                    <span className="font-semibold">
                      v{status.current_version} → v{latest.version}
                    </span>
                    {latest.prerelease && (
                      <Badge variant="outline">{tr("预发布版", "Pre-release")}</Badge>
                    )}
                    {latest.zip_size > 0 && (
                      <span className="text-xs text-muted-foreground">
                        {formatMb(latest.zip_size)}
                      </span>
                    )}
                  </div>
                  {latest.release_url && (
                    <a
                      href={latest.release_url}
                      target="_blank"
                      rel="noreferrer"
                      className="inline-flex items-center gap-1 text-xs text-muted-foreground hover:text-foreground"
                    >
                      {tr("发布页", "Release page")}
                      <ExternalLinkIcon className="size-3" />
                    </a>
                  )}
                </div>

                {notes && (
                  <div className="max-h-36 overflow-y-auto rounded-md bg-muted/50 p-2.5 text-xs whitespace-pre-wrap text-muted-foreground">
                    {notes}
                  </div>
                )}

                {(status.phase === "downloading" ||
                  status.phase === "verifying" ||
                  status.phase === "applying") && (
                  <div className="space-y-1.5">
                    <div className="flex items-center justify-between text-xs text-muted-foreground">
                      <span>{status.message}</span>
                      {status.phase === "downloading" && status.total_bytes > 0 && (
                        <span>
                          {formatMb(status.downloaded_bytes)} / {formatMb(status.total_bytes)} (
                          {Math.round(status.progress * 100)}%)
                        </span>
                      )}
                    </div>
                    <Progress value={Math.round(status.progress * 100)} />
                  </div>
                )}

                {status.busy_reason && (
                  <p className="text-xs text-amber-600 dark:text-amber-400">{status.busy_reason}</p>
                )}

                {status.install_mode === "portable" ? (
                  <div className="flex flex-wrap items-center gap-2">
                    <Button
                      size="sm"
                      disabled={saving || activePhase || Boolean(status.busy_reason)}
                      onClick={handleInstall}
                    >
                      {activePhase && <Spinner />}
                      {tr("立即更新并重启", "Update & restart")}
                    </Button>
                    <Button
                      variant="outline"
                      size="sm"
                      disabled={saving || activePhase}
                      onClick={() =>
                        postSettings(
                          isSkipped ? { clear_skipped: true } : { skipped_version: latest.version },
                        )
                      }
                    >
                      {isSkipped ? tr("取消跳过", "Unskip") : tr("跳过此版本", "Skip this version")}
                    </Button>
                  </div>
                ) : status.install_mode === "git" ? (
                  <div className="space-y-2">
                    <p className="text-xs text-muted-foreground">
                      {tr(
                        "当前为 Git 仓库运行，请在终端执行以下命令升级：",
                        "Running from a git checkout. Update in your terminal with:",
                      )}
                    </p>
                    <div className="flex items-center justify-between gap-2 rounded-md border bg-muted/50 px-2.5 py-1.5 font-mono text-xs">
                      <code>git pull &amp;&amp; uv sync --locked</code>
                      <Button variant="ghost" size="icon-sm" onClick={handleCopyGit}>
                        {copied ? (
                          <CheckIcon className="size-3.5" />
                        ) : (
                          <CopyIcon className="size-3.5" />
                        )}
                      </Button>
                    </div>
                    <Button
                      variant="outline"
                      size="sm"
                      disabled={saving}
                      onClick={() =>
                        postSettings(
                          isSkipped ? { clear_skipped: true } : { skipped_version: latest.version },
                        )
                      }
                    >
                      {isSkipped ? tr("取消跳过", "Unskip") : tr("跳过此版本", "Skip this version")}
                    </Button>
                  </div>
                ) : (
                  <p className="text-xs text-muted-foreground">
                    {tr(
                      "请前往发布页下载新版本并更新。",
                      "Open the release page above to download the new version.",
                    )}
                  </p>
                )}
              </div>
            ) : (
              <p className="text-xs text-muted-foreground">
                {status.checked_at
                  ? tr("当前已是最新版本。", "You are on the latest version.")
                  : tr("尚未检查更新，点击右上角立即检查。", "Not checked yet. Click Check now.")}
              </p>
            )}

            {(localError || status.error) && (
              <p className="rounded-md border border-destructive/40 bg-destructive/10 px-3 py-2 text-xs text-destructive">
                {localError || status.error}
              </p>
            )}

            <div className="space-y-3 border-t pt-3">
              <div className="flex items-center justify-between gap-3">
                <span className="text-xs text-muted-foreground">
                  {tr("更新频道", "Release channel")}
                </span>
                <div className="flex items-center gap-1">
                  <Button
                    variant={status.channel === "stable" ? "secondary" : "ghost"}
                    size="sm"
                    disabled={saving || activePhase}
                    onClick={() => postSettings({ channel: "stable" })}
                  >
                    {tr("正式版", "Stable")}
                  </Button>
                  <Button
                    variant={status.channel === "prerelease" ? "secondary" : "ghost"}
                    size="sm"
                    disabled={saving || activePhase}
                    onClick={() => postSettings({ channel: "prerelease" })}
                  >
                    {tr("预发布版", "Pre-release")}
                  </Button>
                </div>
              </div>

              <div className="space-y-2">
                <div className="flex items-center justify-between gap-3">
                  <span className="text-xs text-muted-foreground">
                    {tr("网络加速", "Download mirror")}
                  </span>
                  <div className="flex items-center gap-1">
                    <Button
                      variant={mirrorChoice === "auto" ? "secondary" : "ghost"}
                      size="sm"
                      disabled={saving || activePhase}
                      onClick={() => {
                        setMirrorChoice("auto");
                        void postSettings({ mirror: "auto" });
                      }}
                    >
                      {tr("自动加速", "Auto")}
                    </Button>
                    <Button
                      variant={mirrorChoice === "direct" ? "secondary" : "ghost"}
                      size="sm"
                      disabled={saving || activePhase}
                      onClick={() => {
                        setMirrorChoice("direct");
                        void postSettings({ mirror: "direct" });
                      }}
                    >
                      {tr("直连", "Direct")}
                    </Button>
                    <Button
                      variant={mirrorChoice === "custom" ? "secondary" : "ghost"}
                      size="sm"
                      disabled={saving || activePhase}
                      onClick={() => setMirrorChoice("custom")}
                    >
                      {tr("自定义", "Custom")}
                    </Button>
                  </div>
                </div>
                {mirrorChoice === "custom" && (
                  <div className="flex items-center gap-2">
                    <Input
                      value={customMirror}
                      onChange={(e) => setCustomMirror(e.target.value)}
                      placeholder="https://ghfast.top/"
                      className="h-8 text-xs"
                    />
                    <Button
                      size="sm"
                      variant="outline"
                      disabled={saving || !customMirror.trim()}
                      onClick={() => postSettings({ mirror: customMirror.trim() })}
                    >
                      {tr("保存", "Save")}
                    </Button>
                  </div>
                )}
                <p className="text-[11px] text-muted-foreground">
                  {tr(
                    "自动加速会先直连 GitHub，超时或失败时自动切换内置镜像；所有安装包均校验 SHA-256。",
                    "Auto tries GitHub directly first and falls back to built-in mirrors on failure; archives are verified with SHA-256.",
                  )}
                </p>
              </div>

              <label className="flex cursor-pointer items-center gap-2 text-xs text-muted-foreground">
                <Checkbox
                  checked={status.auto_check}
                  disabled={saving}
                  onCheckedChange={(checked) => postSettings({ auto_check: Boolean(checked) })}
                />
                {tr(
                  "启动时自动检查更新（每 24 小时一次）",
                  "Check for updates on startup (once per day)",
                )}
              </label>
            </div>
          </div>
        )}
      </PopoverContent>
    </Popover>
  );
}

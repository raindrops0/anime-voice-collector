import { cn } from "cn";
import { FolderOpenIcon, Trash2Icon } from "lucide-react";
import { useEffect, useState } from "react";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Popover, PopoverContent, PopoverTitle, PopoverTrigger } from "@/components/ui/popover";
import { Spinner } from "@/components/ui/spinner";
import { call, type Summary, type WorkspaceInfo } from "../api";
import { tr } from "../language";
import type { Toast } from "../toast";
import { PathInput } from "./PathInput";
import { Tip } from "./Tip";

interface WorkspaceSwitcherProps {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  workspaceName: string;
  onSwitched: (summary: Summary) => void;
  toast: Toast;
}

function shortenPath(path: string, max = 88): string {
  if (path.length <= max) return path;
  const keep = Math.floor((max - 1) / 2);
  return `${path.slice(0, keep)}…${path.slice(-keep)}`;
}

function formatOpened(iso: string | null): string {
  if (!iso) return "";
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return "";
  return d.toLocaleDateString(undefined, { month: "short", day: "numeric" });
}

export function WorkspaceSwitcher({
  open,
  onOpenChange,
  workspaceName,
  onSwitched,
  toast,
}: WorkspaceSwitcherProps) {
  const [items, setItems] = useState<WorkspaceInfo[] | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [busyPath, setBusyPath] = useState<string | null>(null);
  const [customPath, setCustomPath] = useState("");

  useEffect(() => {
    if (!open) return;
    let alive = true;
    setError(null);
    call<WorkspaceInfo[]>("/api/workspaces")
      .then((list) => {
        if (alive) setItems(list);
      })
      .catch((e) => {
        if (alive) setError((e as Error).message);
      });
    return () => {
      alive = false;
    };
  }, [open]);

  const switchTo = async (path: string) => {
    const trimmed = path.trim();
    if (!trimmed) return;
    setBusyPath(trimmed);
    setError(null);
    try {
      const next = await call<Summary>("/api/workspaces/switch", { path: trimmed });
      onSwitched(next);
      setCustomPath("");
      onOpenChange(false);
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setBusyPath(null);
    }
  };

  const forget = async (path: string) => {
    setBusyPath(path);
    setError(null);
    try {
      const next = await call<WorkspaceInfo[]>("/api/workspaces/forget", { path });
      setItems(next);
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setBusyPath(null);
    }
  };

  return (
    <Popover open={open} onOpenChange={onOpenChange}>
      <Tip
        text={tr(
          `切换工作区（当前：${workspaceName}）`,
          `Switch workspace (current: ${workspaceName})`,
        )}
      >
        <PopoverTrigger
          render={
            <Button
              variant="ghost"
              size="sm"
              aria-label={tr(
                `切换工作区（当前：${workspaceName}）`,
                `Switch workspace (current: ${workspaceName})`,
              )}
              className="h-7 flex-none gap-1 px-2 text-xs text-muted-foreground hover:text-foreground"
            />
          }
        >
          <FolderOpenIcon className="size-3.5 shrink-0" />
          <span className="max-[1200px]:hidden">{shortenPath(workspaceName, 24)}</span>
        </PopoverTrigger>
      </Tip>
      <PopoverContent
        side="bottom"
        align="start"
        sideOffset={6}
        finalFocus={false}
        className="flex max-h-[min(80vh,var(--available-height))] w-[min(46rem,calc(100vw-2rem))] flex-col overflow-hidden"
      >
        <div className="border-b px-4 py-3">
          <PopoverTitle className="flex items-center gap-2">
            <FolderOpenIcon className="size-4" />
            {tr("切换工作区", "Switch workspace")}
          </PopoverTitle>
          <p className="mt-0.5 text-xs text-muted-foreground">
            {tr(
              "在同一服务端口上原位切换已知工作区；点击条目即可切换。",
              "Switch between known workspaces in place on this running server. Click a workspace to open it.",
            )}
          </p>
        </div>

        <div className="flex min-h-0 flex-1 flex-col gap-3 overflow-hidden p-4">
          {error && (
            <p className="rounded-md bg-destructive/10 px-3 py-2 text-xs text-destructive">
              {error}
            </p>
          )}

          <div className="min-h-0 flex-1 space-y-1.5 overflow-y-auto pr-0.5">
            {items === null && !error && (
              <div className="flex items-center justify-center py-8">
                <Spinner className="size-5" />
              </div>
            )}
            {items?.map((ws) => {
              const clickable = !ws.active && !ws.missing && !busyPath;
              return (
                <div
                  key={ws.path}
                  role={clickable ? "button" : undefined}
                  tabIndex={clickable ? 0 : undefined}
                  onClick={clickable ? () => void switchTo(ws.path) : undefined}
                  onKeyDown={
                    clickable
                      ? (ev) => {
                          if (ev.key === "Enter" || ev.key === " ") {
                            ev.preventDefault();
                            void switchTo(ws.path);
                          }
                        }
                      : undefined
                  }
                  className={cn(
                    "group flex items-start gap-3 rounded-lg border px-3.5 py-3 text-sm transition-colors",
                    ws.active
                      ? "border-primary/40 bg-accent/60"
                      : ws.missing
                        ? "border-dashed bg-muted/30 text-muted-foreground"
                        : "hover:bg-muted/60",
                  )}
                >
                  <div className="min-w-0 flex-1">
                    <div className="flex flex-wrap items-center gap-1.5">
                      <span className="font-medium text-foreground">{ws.name}</span>
                      {ws.active && (
                        <Badge variant="secondary" className="h-5 text-[11px]">
                          {tr("当前", "Active")}
                        </Badge>
                      )}
                      {ws.missing && (
                        <Badge variant="outline" className="h-5 border-dashed text-[11px]">
                          {tr("文件夹不存在", "Missing")}
                        </Badge>
                      )}
                      {ws.last_opened && (
                        <span className="ml-auto text-xs text-muted-foreground">
                          {formatOpened(ws.last_opened)}
                        </span>
                      )}
                    </div>
                    <Tip text={ws.path}>
                      <div className="mt-0.5 truncate text-xs text-muted-foreground">
                        {shortenPath(ws.path)}
                      </div>
                    </Tip>
                    {!ws.missing && (
                      <div className="mt-1 flex flex-wrap items-center gap-x-2.5 gap-y-0.5 text-xs text-muted-foreground">
                        <span>{tr(`${ws.episodes} 集`, `${ws.episodes} ep`)}</span>
                        <span>{tr(`${ws.clips} 句`, `${ws.clips} clips`)}</span>
                        {ws.targets.length > 0 && (
                          <span>
                            {ws.targets
                              .slice(0, 4)
                              .map((t) => `${t.name}: ${t.confirmed}`)
                              .join(" · ")}
                            {ws.targets.length > 4 ? ` +${ws.targets.length - 4}` : ""}
                          </span>
                        )}
                      </div>
                    )}
                  </div>
                  {!ws.active && (
                    <Tip text={tr("从列表中移除", "Remove from list")}>
                      <Button
                        variant="ghost"
                        size="icon-xs"
                        className={cn(
                          "shrink-0",
                          !ws.missing &&
                            "opacity-0 group-focus-within:opacity-100 group-hover:opacity-100",
                        )}
                        disabled={!!busyPath}
                        onClick={(e) => {
                          e.stopPropagation();
                          void forget(ws.path);
                        }}
                      >
                        <Trash2Icon className="size-3.5" />
                      </Button>
                    </Tip>
                  )}
                  {busyPath === ws.path && <Spinner className="mt-1 size-4 shrink-0" />}
                </div>
              );
            })}
          </div>

          <div className="space-y-1.5 border-t pt-3">
            <div className="text-xs font-medium text-foreground">
              {tr("打开其他工作区文件夹", "Open another workspace folder")}
            </div>
            <div className="flex min-w-0 items-center gap-1.5">
              <PathInput
                kind="folder"
                value={customPath}
                onChange={setCustomPath}
                placeholder={tr("输入或选择工作区文件夹路径", "Type or browse a workspace folder")}
                toast={toast}
                className="flex-1"
              />
              <Button
                type="button"
                className="shrink-0"
                disabled={!customPath.trim() || !!busyPath}
                onClick={() => void switchTo(customPath)}
              >
                {tr("打开", "Open")}
              </Button>
            </div>
          </div>
        </div>
      </PopoverContent>
    </Popover>
  );
}

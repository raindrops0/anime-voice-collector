"""Add an episode from the interface. The page fills in the video and subtitle paths, and the server
runs `avoc add` in a separate process, the same command as on the command line.

A separate process keeps the GPU memory of voice separation out of the server, lets the person stop
it, and a crash there does not take the interface down. Only one episode is added at a time;
several episodes wait in a queue and are added one after another. Each line the command prints is
kept, so the page can show the progress.

The files each episode was started with are written to `adding.json` in the workspace and kept
until the episode is added. Queued episodes are written there before they start. So an episode
that was stopped, failed, still waiting, or cut off when the server restarted is still listed
after a restart, and can be carried on with the same files.
"""

from __future__ import annotations

import contextlib
import json
import math
import os
import re
import shutil
import subprocess
import sys
import threading
import time
from collections.abc import Callable
from functools import wraps
from pathlib import Path
from typing import Any
from uuid import uuid4

from avoc.language import LANGUAGE, say
from avoc.pipeline import PROGRESS_MARK
from avoc.storage import connect

KEEP_LINES = 200
"""How many of the latest output lines are kept for the page."""
COLOR_CODES = re.compile(r"\x1b\[[0-9;]*m")
"""Terminal color codes some libraries put in their warnings."""
PROGRESS_BAR = re.compile(r"\d+%\|")
"""A tqdm progress bar, such as ` 3%|▎   | 44/1429 [02:32<1:26:44, 3.76s/it]`. It redraws itself
with a carriage return, which reading the output in text mode turns into separate lines."""
RECORD = "adding.json"
"""In the workspace: episode name -> the files and choices it was started with."""
STOP_WITH_INTERFACE = "AVOC_STOP_WITH_INTERFACE"
"""Set for the `avoc add` the interface starts, to the server's process number; see
`stop_with_interface`."""


def clean_path(text: str) -> Path:
    """A path pasted from the file manager often has quotes around it."""
    return Path(text.strip().strip('"').strip("'"))


def stop_with_interface(server: int) -> None:
    """Called in `avoc add` when the interface started it. When the server process ends (a
    restart under `--reload`, a closed terminal, or a crash), stop as if Ctrl+C was pressed, so
    the usual clean-up runs (a half-cut folder is deleted) and the command does not run on unseen,
    holding the GPU.

    On Windows, wait on the server process itself. Waiting on the input instead (the server keeps
    it open and never writes to it, so it ends only with the server) makes numpy's OpenBLAS hang
    forever while it loads: a thread blocked reading a pipe stops it from starting. Elsewhere,
    wait for the input to end."""
    import _thread

    def watch() -> None:
        if sys.platform == "win32":
            import ctypes

            synchronize, forever = 0x00100000, 0xFFFFFFFF
            kernel = ctypes.windll.kernel32
            kernel.OpenProcess.restype = ctypes.c_void_p
            kernel.WaitForSingleObject.argtypes = [ctypes.c_void_p, ctypes.c_uint32]
            handle = kernel.OpenProcess(synchronize, False, server)
            if not handle:  # Already gone.
                _thread.interrupt_main()
                return
            kernel.WaitForSingleObject(handle, forever)
        else:
            sys.stdin.buffer.read()
        _thread.interrupt_main()

    threading.Thread(target=watch, daemon=True).start()


def _remove(folder: Path) -> bool:
    """Delete a half-built episode folder. On Windows a file may stay locked for a moment after the
    process that wrote it ends."""
    for _ in range(10):
        try:
            shutil.rmtree(folder)
            return True
        except FileNotFoundError:
            return True
        except OSError:
            time.sleep(0.5)
    return not folder.exists()


def serial(method: Any) -> Any:
    @wraps(method)
    def run(self: Adding, *args: Any, **kwargs: Any) -> Any:
        with self._start_lock:
            return method(self, *args, **kwargs)

    return run


class Adding:
    def __init__(self, workspace: Path, on_done: Callable[[str], None]) -> None:
        self.workspace = workspace
        self.on_done = on_done
        """Called with the episode name after the command succeeds, before the page is told it is
        done. The server reloads the workspace here."""
        self.lock = threading.RLock()
        self._start_lock = threading.RLock()
        self.job_id: str | None = None
        self.process: subprocess.Popen[str] | None = None
        self.episode: str | None = None
        self.lines: list[str] = []
        """What the command prints as it goes: one line per step."""
        self.errors: list[str] = []
        """What it prints to stderr: warnings from the libraries it uses, and the reason when it
        fails. The page shows these only when it fails, so the progress stays readable."""
        self.bar = ""
        """The latest progress bar the libraries draw on stderr (voice separation, for example),
        shown on its own line so a long step does not look stuck."""
        self.state = "idle"
        """idle, running, done, failed or stopped."""
        self.started = 0.0
        self.finished = 0.0
        self.ended = threading.Event()
        self.program = [sys.executable, "-m", "avoc"]
        """How to run avoc. Tests swap in a small script."""
        self._records_lock = threading.RLock()
        self.waiting: list[str] = []
        """Queued episodes not started yet, in order. Each is in the record already."""
        self.queue: dict[str, str] = {}
        """Every episode of the latest queue, in order -> waiting, running, done, failed or
        stopped. Empty when a single episode was added."""
        self.all_ended = threading.Event()
        """Set when nothing is running and nothing is waiting."""
        self.all_ended.set()
        self.prefetch_enabled = True
        """Whether to pre-extract the next queued episode's audio on CPU while the current
        episode runs on GPU."""
        self._prefetch_lock = threading.Lock()
        self._prefetch_done: dict[str, tuple[Path, str, str | None]] = {}
        self._prefetch_active: set[str] = set()
        self._prefetch_tokens: set[threading.Event] = set()
        self._prefetch_tls = threading.local()

    def _folder(self, name: str) -> Path:
        return self.workspace / "episodes" / name

    def _cut(self, name: str) -> bool:
        """Whether the slowest step, cutting the clips, is done: it writes episode.json last."""
        return (self._folder(name) / "episode.json").exists()

    def _records(self) -> dict[str, dict[str, Any]]:
        from avoc.project import read_json

        with self._records_lock:
            path = self.workspace / RECORD
            return read_json(path) if path.is_file() else {}

    def _change_records(self, change: Callable[[dict[str, dict[str, Any]]], None]) -> None:
        from avoc.project import write_json

        with self._records_lock:
            records = self._records()
            change(records)
            path = self.workspace / RECORD
            if records:
                self.workspace.mkdir(parents=True, exist_ok=True)
                write_json(path, records)
            else:
                path.unlink(missing_ok=True)

    def not_cut(self) -> list[str]:
        """Episodes started earlier whose clips were never cut: they cannot be loaded, so they are
        listed only from the record. The one being added now is left out."""
        with self.lock:
            busy = {self.episode} if self.state == "running" else set()
            busy |= set(self.waiting)
        return [n for n in self._records() if n not in busy and not self._cut(n)]

    def drop_records(self, names: set[str]) -> None:
        """Forget the record of these episodes: added, given up, or loading in full (including
        ones finished from the command line)."""

        def drop(records: dict[str, dict[str, Any]]) -> None:
            for name in names & records.keys():
                del records[name]

        if names & self._records().keys():
            self._change_records(drop)

    def status(self) -> dict[str, Any]:
        with self.lock:
            end = self.finished if self.state != "running" else time.time()
            return {
                "id": self.job_id,
                "state": self.state,
                "episode": self.episode,
                "cut": self.episode is not None and self._cut(self.episode),
                "lines": list(self.lines),
                "errors": list(self.errors),
                "bar": self.bar,
                "seconds": round(end - self.started) if self.started else 0,
                "queue": [{"episode": n, "state": s} for n, s in self.queue.items()],
            }

    @serial
    def start(
        self,
        video: Path,
        subtitles: Path,
        offset: float | None = None,
        name: str | None = None,
        styles: list[str] | None = None,
        spoken: str | None = None,
        display_subtitles: Path | None = None,
        job_id: str | None = None,
        vocals: Path | None = None,
        skip_separation: bool = False,
        move_vocals: bool = False,
    ) -> dict[str, Any]:
        """Check what can be checked at once, then start `avoc add` in the background. Raises
        ValueError with a reason the person can act on. `styles` are the subtitle styles that hold
        the dialogue; None lets `avoc add` pick them. `spoken` is the language spoken; None lets
        it read the audio track's tag."""
        with self.lock:
            if self.state == "running" or (self.process is not None and not self.ended.is_set()):
                raise ValueError(
                    say(
                        f"正在加 {self.episode}，等它做完再加下一集",
                        f"{self.episode} is still being added. Wait for it to finish",
                    )
                )
        name = self._check(
            video,
            subtitles,
            offset,
            name,
            styles,
            display_subtitles,
            vocals,
            skip_separation,
        )
        with self.lock:
            if name not in self.queue:  # A single episode, not one from the queue.
                self.queue = {}
        self._remember(
            name,
            video,
            subtitles,
            offset,
            styles,
            spoken,
            display_subtitles,
            job_id=job_id,
            vocals=vocals,
            skip_separation=skip_separation,
            move_vocals=move_vocals,
        )
        return self._launch(
            name,
            video,
            subtitles,
            offset,
            styles,
            spoken,
            display_subtitles,
            vocals,
            skip_separation,
            move_vocals,
        )

    def _check(
        self,
        video: Path,
        subtitles: Path,
        offset: float | None,
        name: str | None,
        styles: list[str] | None,
        display_subtitles: Path | None,
        vocals: Path | None = None,
        skip_separation: bool = False,
    ) -> str:
        """Everything about one episode that can be checked before it starts. Returns its name."""
        from avoc.pipeline import find_episode_by_video
        from avoc.pipeline import next_episode_name as next_name
        from avoc.project import validate_name

        # A name typed in the form is checked first, before anything that depends on the machine.
        if name:
            validate_name(name)
        for path, what in ((video, say("视频", "video")), (subtitles, say("字幕", "subtitles"))):
            if not path.is_file():
                raise ValueError(
                    say(f"找不到{what}文件：{path}", f"cannot find the {what}: {path}")
                )
        if display_subtitles is not None and not display_subtitles.is_file():
            raise ValueError(
                say(
                    f"找不到辅助字幕文件：{display_subtitles}",
                    f"cannot find the secondary subtitles: {display_subtitles}",
                )
            )
        if skip_separation and vocals is not None:
            raise ValueError(
                say(
                    "不能同时选择跳过分离和指定单独的人声文件",
                    "cannot both skip separation and give a separate vocal track",
                )
            )
        if vocals is not None and not vocals.is_file():
            raise ValueError(
                say(f"找不到人声文件：{vocals}", f"cannot find the vocal track: {vocals}")
            )
        from avoc.stages.subtitle import load_dialogue

        if not load_dialogue(subtitles, styles):
            raise ValueError(say("字幕里没有台词", "there are no dialogue lines in the subtitles"))
        if offset is not None and not math.isfinite(offset):
            raise ValueError(say("字幕偏移必须是一个数", "the subtitle offset must be a number"))
        if shutil.which("ffmpeg") is None or shutil.which("ffprobe") is None:
            from avoc.doctor import ffmpeg_howto

            raise ValueError(say("没找到 FFmpeg。", "FFmpeg was not found. ") + ffmpeg_howto())
        records = self._records()
        recorded = next((n for n, r in records.items() if r["video"] == str(video.resolve())), None)
        name = (
            name or find_episode_by_video(self.workspace, video) or recorded
            or next_name(self.workspace)
        )  # fmt: skip
        validate_name(name)
        folder = self._folder(name)
        # A folder left half-built by a run that was cut off before it could clean up. The record
        # says it was ours, and nothing is running now, so it can go.
        if name in records and folder.is_dir() and not self._cut(name) and not _remove(folder):
            raise ValueError(
                say(
                    f"删不掉 {name} 上次做了一半的文件，可能上次的处理还没完全停下。等一会儿再试",
                    f"Cannot delete the half-built files of {name}; the last run may not have "
                    "fully stopped yet. Try again in a moment",
                )
            )
        return name

    def _remember(
        self,
        name: str,
        video: Path,
        subtitles: Path,
        offset: float | None,
        styles: list[str] | None,
        spoken: str | None,
        display_subtitles: Path | None,
        job_id: str | None = None,
        vocals: Path | None = None,
        skip_separation: bool = False,
        move_vocals: bool = False,
    ) -> None:
        def path(p: Path | None) -> str | None:
            return str(p.resolve()) if p is not None else None

        def remember(records: dict[str, dict[str, Any]]) -> None:
            records[name] = {
                "video": path(video),
                "subtitles": path(subtitles),
                "display_subtitles": path(display_subtitles),
                "vocals": path(vocals),
                "skip_separation": skip_separation,
                "move_vocals": move_vocals,
                "offset": offset,
                "styles": styles,
                "spoken": spoken,
                "job": job_id or records.get(name, {}).get("job", uuid4().hex),
            }

        self._change_records(remember)
        record = self._records()[name]
        (self.workspace / "labels").mkdir(parents=True, exist_ok=True)
        db = connect(self.workspace / "labels" / "workspace.sqlite3")
        try:
            db.execute(
                "INSERT OR IGNORE INTO jobs(id,kind,state,body) VALUES (?,'add','queued',?)",
                (record["job"], json.dumps({"name": name, **record})),
            )
        finally:
            db.close()

    def _launch(
        self,
        name: str,
        video: Path,
        subtitles: Path,
        offset: float | None,
        styles: list[str] | None,
        spoken: str | None,
        display_subtitles: Path | None,
        vocals: Path | None = None,
        skip_separation: bool = False,
        move_vocals: bool = False,
    ) -> dict[str, Any]:
        command = [*self.program, "add", str(self.workspace), str(video),
                   "--subs", str(subtitles), "--name", name]  # fmt: skip
        if display_subtitles is not None:
            command += ["--display-subs", str(display_subtitles)]
        if vocals is not None:
            command += ["--vocals", str(vocals)]
            if move_vocals:
                command += ["--move-vocals"]
        prefetched: Path | None = None
        if not self._cut(name):
            with self._prefetch_lock:
                entry = self._prefetch_done.pop(name, None)
            if entry is not None:
                candidate, cached_video, cached_spoken = entry
                if candidate.is_file() and cached_video == str(video) and cached_spoken == spoken:
                    prefetched = candidate
                    command += ["--audio", str(prefetched), "--move-audio"]
                else:
                    candidate.unlink(missing_ok=True)
        if skip_separation:
            command += ["--skip-separation"]
        if offset is not None:
            command += ["--offset", str(offset)]
        if styles is not None:
            command += ["--styles", ",".join(styles)]
        if spoken is not None:
            command += ["--spoken", spoken]
        environment = {
            **os.environ,
            "AVOC_LANGUAGE": LANGUAGE.get(),
            "AVOC_MARK_PROGRESS": "1",
            "PYTHONIOENCODING": "utf-8",
            "PYTHONUNBUFFERED": "1",
            # A plain traceback instead of typer's boxed one: its last line is the reason, and
            # the page shows the last lines.
            "_TYPER_STANDARD_TRACEBACK": "1",
            STOP_WITH_INTERFACE: str(os.getpid()),
        }
        record = self._records()[name]
        job_id_val = record["job"]
        (self.workspace / "labels").mkdir(parents=True, exist_ok=True)
        db = connect(self.workspace / "labels" / "workspace.sqlite3")
        try:
            from avoc.jobs import alive

            db.execute("BEGIN IMMEDIATE")
            running = db.execute(
                "SELECT pid FROM jobs WHERE kind='add' "
                "AND state IN ('running','cancelling') AND id!=?",
                (job_id_val,),
            ).fetchall()
            if any(alive(pid) for (pid,) in running):
                if prefetched is not None:
                    prefetched.unlink(missing_ok=True)
                raise ValueError("Another process is adding an episode to this workspace")
            db.execute(
                "INSERT OR IGNORE INTO jobs(id,kind,state,body) VALUES (?,'add','queued',?)",
                (job_id_val, json.dumps({"name": name, **record})),
            )
            db.execute(
                "UPDATE jobs SET state='running',pid=?,error=NULL WHERE id=?",
                (os.getpid(), job_id_val),
            )
            db.commit()
        finally:
            db.close()
        try:
            process = subprocess.Popen(
                command,
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                encoding="utf-8",
                errors="replace",
                env=environment,
                # Its own process group, so stopping it also stops the FFmpeg it started.
                start_new_session=sys.platform != "win32",
                creationflags=subprocess.CREATE_NEW_PROCESS_GROUP if sys.platform == "win32" else 0,
            )
        except OSError as exc:
            if prefetched is not None:
                prefetched.unlink(missing_ok=True)
            db = connect(self.workspace / "labels" / "workspace.sqlite3")
            try:
                db.execute(
                    "UPDATE jobs SET state='failed',pid=NULL,error=? WHERE id=?",
                    (str(exc), job_id_val),
                )
            finally:
                db.close()
            raise
        with self.lock:
            self.job_id = job_id_val
            self.process, self.episode, self.lines, self.errors = process, name, [], []
            self.bar = ""
            self.state, self.started, self.finished = "running", time.time(), 0.0
            self.ended = threading.Event()
            self.all_ended.clear()
            if name in self.queue:
                self.queue[name] = "running"
        threading.Thread(target=self._watch_cancel, args=(process, job_id_val), daemon=True).start()
        threading.Thread(target=self._follow, args=(process, name, job_id_val), daemon=True).start()
        self._schedule_prefetch()
        return self.status()

    def _prefetch_audio(self, name: str, video: Path, spoken: str | None) -> Path | None:
        """Extract the next queued episode's audio track on CPU so GPU separation can start
        without waiting when it becomes active. Returns None on any error so `avoc add` falls back
        to normal extraction."""
        from avoc.audio import audio_tracks, extract_audio
        from avoc.pipeline import choose_track

        cancel: threading.Event | None = getattr(self._prefetch_tls, "cancel", None)
        if (cancel is not None and cancel.is_set()) or not video.is_file():
            return None
        tracks = audio_tracks(video)
        if not tracks:
            return None
        track, _, _ = choose_track(tracks, spoken)
        prefetch_dir = self.workspace / ".prefetch"
        prefetch_dir.mkdir(parents=True, exist_ok=True)
        tag = uuid4().hex[:8]
        part = prefetch_dir / f"{name}.{tag}.part.flac"
        dest = prefetch_dir / f"{name}.{tag}.source.flac"
        try:
            extract_audio(video, part, track or 0)
            if cancel is not None and cancel.is_set():
                part.unlink(missing_ok=True)
                return None
            part.replace(dest)
            return dest
        except Exception:
            part.unlink(missing_ok=True)
            return None

    def _schedule_prefetch(self) -> None:
        if not self.prefetch_enabled:
            return
        with self.lock:
            next_name = self.waiting[0] if self.waiting else None
        if next_name is None or self._cut(next_name):
            return
        record = self._records().get(next_name)
        if not record or not record.get("video"):
            return
        cancel = threading.Event()
        with self._prefetch_lock:
            if next_name in self._prefetch_done or next_name in self._prefetch_active:
                return
            self._prefetch_active.add(next_name)
            self._prefetch_tokens.add(cancel)
        video = Path(record["video"])
        spoken = record.get("spoken")

        def _worker() -> None:
            self._prefetch_tls.cancel = cancel
            try:
                produced = self._prefetch_audio(next_name, video, spoken)
                if produced is not None:
                    with self._prefetch_lock:
                        if not cancel.is_set():
                            self._prefetch_done[next_name] = (produced, str(video), spoken)
                        else:
                            produced.unlink(missing_ok=True)
            except Exception:
                pass
            finally:
                with self._prefetch_lock:
                    self._prefetch_active.discard(next_name)
                    self._prefetch_tokens.discard(cancel)

        threading.Thread(target=_worker, daemon=True, name=f"avoc-prefetch-{next_name}").start()

    def _watch_cancel(self, process: subprocess.Popen[str], job: str) -> None:
        db = connect(self.workspace / "labels" / "workspace.sqlite3")
        try:
            while process.poll() is None:
                row = db.execute("SELECT state FROM jobs WHERE id=?", (job,)).fetchone()
                if row and row[0] == "cancelling":
                    self.stop()
                    return
                time.sleep(0.5)
        finally:
            db.close()

    def _follow(self, process: subprocess.Popen[str], name: str, job_id: str) -> None:
        """Collect the output until the command ends. Then reload the workspace whenever the
        episode got as far as cutting clips, even if it failed or was stopped later, so an
        unfinished episode shows up in the list of episodes not loaded, with a button to carry
        on."""
        assert process.stdout is not None and process.stderr is not None
        code = 1
        stopped = False
        try:
            errors = threading.Thread(target=self._collect, args=(process.stderr, "errors"))
            errors.start()
            self._collect(process.stdout, "lines")
            errors.join()
            code = process.wait()
            if process.stdin is not None:
                with contextlib.suppress(Exception):
                    process.stdin.close()
            folder = self._folder(name)
            with self.lock:
                stopped = self.state == "stopped"
            if stopped and folder.is_dir() and not self._cut(name):
                # Stopped before the clips were cut: delete the half-built folder, so the next try
                # is not refused.
                _remove(folder)
            if code == 0 and not stopped:
                # Bump the DB revision before reloading so `on_done` -> `reload()` sees the new
                # revision right away instead of forcing a second reload on the next request.
                with contextlib.suppress(Exception):
                    (self.workspace / "labels").mkdir(parents=True, exist_ok=True)
                    db = connect(self.workspace / "labels" / "workspace.sqlite3")
                    try:
                        db.execute("UPDATE state SET revision=revision+1 WHERE singleton=1")
                    finally:
                        db.close()
            if self._cut(name):
                try:
                    self.on_done(name)
                except Exception as exc:  # The episode is on disk; only loading it failed.
                    with self.lock:
                        self.errors.append(str(exc))
                    code = code or 1
            if code == 0 and not stopped:
                with contextlib.suppress(Exception):
                    self.drop_records({name})
        except Exception as exc:
            with self.lock:
                self.errors.append(str(exc))
            code = code or 1
        finally:
            with self.lock:
                if self.state == "running":
                    self.state = "done" if code == 0 else "failed"
                final_state = self.state
                final_errors = "\n".join(self.errors) if code else None
                self.finished = time.time()
                if name in self.queue:
                    self.queue[name] = final_state
            with contextlib.suppress(Exception):
                (self.workspace / "labels").mkdir(parents=True, exist_ok=True)
                db = connect(self.workspace / "labels" / "workspace.sqlite3")
                try:
                    db.execute(
                        "UPDATE jobs SET state=?,result=?,error=? WHERE id=?",
                        (
                            final_state,
                            json.dumps({"episode": name}),
                            final_errors,
                            job_id,
                        ),
                    )
                finally:
                    db.close()
            self.ended.set()
            # A failed episode does not hold up the rest; it stays listed to be carried on.
            self._next()

    @serial
    def enqueue(
        self,
        episodes: list[dict[str, Any]],
        offset: float | None = None,
        styles: list[str] | None = None,
        spoken: str | None = None,
        skip_separation: bool = False,
        move_vocals: bool = False,
    ) -> dict[str, Any]:
        """Add several episodes one after another. Each of `episodes` has `name`, `video`,
        `subtitles` and maybe `display_subtitles`; the other choices are the same for all. All are
        checked before any starts, and every problem is given at once. A queue already running
        gets these added to its end."""
        if not episodes:
            raise ValueError(say("没有要加的集", "there are no episodes to add"))
        names = [e["name"] for e in episodes]
        if repeated := sorted({n for n in names if names.count(n) > 1}):
            raise ValueError(
                say(f"集名重复：{'、'.join(repeated)}", f"repeated names: {', '.join(repeated)}")
            )
        with self.lock:
            busy = {self.episode} if self.state == "running" else set()
            busy |= set(self.waiting)
        problems: dict[str, list[str]] = {}
        """Reason -> the episodes it holds back, so a reason all share, such as no token, is
        said once."""
        for e in episodes:
            try:
                if e["name"] in busy:
                    raise ValueError(say("已经在加了", "already queued"))
                self._check(
                    e["video"],
                    e["subtitles"],
                    offset,
                    e["name"],
                    styles,
                    e.get("display_subtitles"),
                    vocals=e.get("vocals"),
                    skip_separation=skip_separation,
                )
            except ValueError as exc:
                problems.setdefault(str(exc), []).append(e["name"])
        if problems:
            raise ValueError(
                "\n".join(
                    reason if len(held) == len(episodes) > 1 else f"{', '.join(held)}: {reason}"
                    for reason, held in problems.items()
                )
            )
        for e in episodes:
            self._remember(
                e["name"],
                e["video"],
                e["subtitles"],
                offset,
                styles,
                spoken,
                e.get("display_subtitles"),
                vocals=e.get("vocals"),
                skip_separation=skip_separation,
                move_vocals=move_vocals,
            )
        return self._queue(names)

    @serial
    def carry_on_all(self, names: list[str]) -> dict[str, Any]:
        """Queue unfinished episodes again, with the files each was started with."""
        from avoc.project import validate_name

        known = self._records()
        for name in names:
            validate_name(name)
            if name not in known and not self._cut(name):
                raise ValueError(
                    say(
                        f"{name} 还没切好片段，没法接着做。重新加这一集",
                        f"{name} has no clips yet, so it cannot be continued. Add it again",
                    )
                )
        return self._queue(names)

    @serial
    def _queue(self, names: list[str]) -> dict[str, Any]:
        # Reset previously stopped/failed/interrupted jobs back to queued so carry_on_all() and
        # re-enqueue() do not immediately skip them in _next().
        records = self._records()
        job_ids = [(records[n]["job"],) for n in names if n in records and records[n].get("job")]
        if job_ids:
            (self.workspace / "labels").mkdir(parents=True, exist_ok=True)
            db = connect(self.workspace / "labels" / "workspace.sqlite3")
            try:
                db.executemany(
                    "UPDATE jobs SET state='queued',error=NULL,pid=NULL WHERE id=? "
                    "AND state IN ('stopped','failed','interrupted')",
                    job_ids,
                )
            finally:
                db.close()
        with self.lock:
            fresh = self.state != "running" and not self.waiting
            if fresh:
                self.queue = {}
            self.waiting += [n for n in names if n not in self.waiting]
            for name in names:
                self.queue[name] = "waiting"
            self.all_ended.clear()
        if fresh:
            self._next()
        else:
            self._schedule_prefetch()
        return self.status()

    @serial
    def _next(self) -> None:
        """Start the next waiting episode. One that cannot start (its file was moved, say) is
        marked failed with the reason, and the one after it is tried."""
        while True:
            with self.lock:
                if self.state == "running" or not self.waiting:
                    if self.state != "running":
                        self.all_ended.set()
                    return
                name = self.waiting.pop(0)
            record = self._records().get(name, {})
            job_id = record.get("job")
            saved = None
            with contextlib.suppress(Exception):
                (self.workspace / "labels").mkdir(parents=True, exist_ok=True)
                db = connect(self.workspace / "labels" / "workspace.sqlite3")
                try:
                    saved = db.execute("SELECT state FROM jobs WHERE id=?", (job_id,)).fetchone()
                finally:
                    db.close()
            if saved and saved[0] == "stopped":
                with self.lock:
                    self.queue[name] = "stopped"
                continue
            try:
                self.carry_on(name)
                return
            except (ValueError, OSError) as exc:
                with self.lock:
                    self.queue[name] = "failed"
                    self.episode, self.state, self.lines = name, "failed", []
                    self.errors = [str(exc)]
                    self.started = self.finished = time.time()
                if job_id:
                    with contextlib.suppress(Exception):
                        db = connect(self.workspace / "labels" / "workspace.sqlite3")
                        try:
                            db.execute(
                                "UPDATE jobs SET state='failed', error=? WHERE id=?",
                                (str(exc), job_id),
                            )
                        finally:
                            db.close()

    def _collect(self, stream: Any, into: str) -> None:
        for line in stream:
            line = COLOR_CODES.sub("", line).rstrip()
            # Output lines without the mark come from a library printing to the same output.
            target = "errors" if into == "lines" and not line.startswith(PROGRESS_MARK) else into
            line = line.removeprefix(PROGRESS_MARK)
            if PROGRESS_BAR.search(line):
                with self.lock:
                    self.bar = line.strip()
            elif line:
                with self.lock:
                    setattr(self, target, [*getattr(self, target)[-(KEEP_LINES - 1) :], line])

    def stop(self) -> dict[str, Any]:
        """Stop the running command, and wait until it has ended and been cleaned up. Clips and
        voiceprints already made are kept, and adding the same episode again carries on from
        there."""
        with self.lock:
            process = self.process
            running = self.state == "running" and process is not None
            # Always clear waiting episodes even if stop() arrives between queued items.
            waiting = list(self.waiting)
            for name in self.waiting:
                self.queue[name] = "stopped"
            self.waiting = []
            if running:
                self.state = "stopped"
            elif not waiting:
                return self.status()
        with self._prefetch_lock:
            for token in self._prefetch_tokens:
                token.set()
            for path, _, _ in self._prefetch_done.values():
                path.unlink(missing_ok=True)
            self._prefetch_done.clear()
        shutil.rmtree(self.workspace / ".prefetch", ignore_errors=True)
        records = self._records()
        if waiting:
            db = connect(self.workspace / "labels" / "workspace.sqlite3")
            try:
                db.executemany(
                    "UPDATE jobs SET state='stopped' WHERE id=? AND state='queued'",
                    [(records.get(n, {}).get("job"),) for n in waiting],
                )
            finally:
                db.close()
        if not running or process is None:
            return self.status()
        if sys.platform == "win32":
            # /T also ends the FFmpeg it started.
            subprocess.run(
                ["taskkill", "/PID", str(process.pid), "/T", "/F"],
                capture_output=True,
                check=False,
            )
        else:
            import signal

            with contextlib.suppress(ProcessLookupError):
                os.killpg(process.pid, signal.SIGTERM)
        self.ended.wait(timeout=30)
        return self.status()

    def carry_on(self, name: str) -> dict[str, Any]:
        """Start an unfinished episode again with the files it was started with: from the record,
        or, for an episode added before there was one, from its episode.json."""
        from avoc.project import read_episode, validate_name

        validate_name(name)
        record = self._records().get(name)
        meta = read_episode(self._folder(name)) if self._cut(name) else None
        if record is None and meta is None:
            raise ValueError(
                say(
                    f"{name} 还没切好片段，没法接着做。重新加这一集",
                    f"{name} has no clips yet, so it cannot be continued. Add it again",
                )
            )
        if record is None:
            assert meta is not None
            video, subtitles = Path(meta["video"]), Path(meta["subtitles"])
            return self.start(video, subtitles, offset=meta.get("subtitle_offset"), name=name)

        def path(key: str) -> Path | None:
            return Path(record[key]) if record.get(key) else None

        skip_sep = bool(record.get("skip_separation"))
        vocals = (
            None
            if skip_sep
            else (Path(meta["vocals"]) if meta and meta.get("vocals") else path("vocals"))
        )
        return self.start(
            Path(record["video"]),
            Path(record["subtitles"]),
            # Once the clips are cut the offset is known, so no token is needed to measure it.
            meta.get("subtitle_offset") if meta else record.get("offset"),
            name,
            record.get("styles"),
            record.get("spoken"),
            path("display_subtitles"),
            vocals=vocals,
            skip_separation=skip_sep,
            move_vocals=bool(record.get("move_vocals")),
        )

    def forget(self, name: str) -> None:
        """Give up an episode whose clips were never cut: delete its record and any half-built
        folder. An episode with clips is kept; deleting it is a separate matter."""
        from avoc.project import validate_name

        validate_name(name)
        with self.lock:
            if (self.state == "running" and self.episode == name) or name in self.waiting:
                raise ValueError(
                    say(f"{name} 正在加，先停下", f"{name} is being added. Stop it first")
                )
        if self._cut(name):
            raise ValueError(
                say(
                    f"{name} 已经切好了片段，这里不删",
                    f"{name} already has its clips, so it is not deleted here",
                )
            )
        folder = self._folder(name)
        if folder.is_dir() and not _remove(folder):
            raise ValueError(
                say(
                    f"删不掉 {name} 做了一半的文件，可能还在用。等一会儿再试",
                    f"Cannot delete the half-built files of {name}; they may still be in use. "
                    "Try again in a moment",
                )
            )
        self.drop_records({name})

"""Write an export from a saved selection, without holding the workspace lock."""

from __future__ import annotations

import csv
import json
import shutil
from collections import Counter
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from uuid import uuid4

from avoc.project import free_export_folder
from avoc.stages.export import export, summarize


@dataclass(frozen=True)
class ExportClip:
    id: str
    episode: str
    start: float
    end: float


def run_export(
    plan: dict[str, Any], job: str | None = None, cancelled: Any = None
) -> dict[str, Any]:
    out = Path(plan["out"])
    resolved_out = out.resolve()
    if resolved_out == resolved_out.parent:
        raise ValueError("Cannot export directly into a drive or filesystem root; pick a subfolder")
    receipt = out / "export.json"
    if job and receipt.is_file():
        saved = json.loads(receipt.read_text(encoding="utf-8"))
        if saved.get("job") == job and all((out / p).is_file() for p in saved["files"]):
            return {**saved["result"], "next": str(free_export_folder(Path(plan["workspace"])))}
    if out.exists() and (not out.is_dir() or any(out.iterdir())):
        raise ValueError("The export folder is not empty; choose another folder")
    stage = out.parent / f".{out.name}.{job or uuid4().hex}.partial"
    if stage.resolve().parent != resolved_out.parent:
        raise ValueError("The temporary export must stay beside the chosen folder")
    assigned = {name: [ExportClip(**c) for c in clips] for name, clips in plan["assigned"].items()}
    try:
        written = export(
            assigned,
            {n: Path(p) for n, p in plan["vocals"].items()},
            stage,
            folders=plan["folders"],
            cancelled=cancelled,
            sample_rate=plan.get("sample_rate"),
        )
        ids = {(c.episode, c.start, c.end): c.id for clips in assigned.values() for c in clips}
        if plan["form"] == "gpt-sovits":
            lines = []
            for item in written:
                clip_id = item.clip_id or ids[item.episode, item.start, item.end]
                text = plan["texts"][clip_id]
                text = " ".join(text.replace("|", " ").split())
                final = out / item.path.relative_to(stage)
                lines.append(
                    f"{final}|{plan['folders'][item.name]}|{plan['languages'][item.episode]}|{text}"
                )
            (stage / "train.list").write_text("\n".join(lines) + "\n", encoding="utf-8")
        elif plan["form"] == "fish-speech":
            for item in written:
                clip_id = item.clip_id or ids[item.episode, item.start, item.end]
                text = " ".join(plan["texts"][clip_id].split())
                item.path.with_suffix(".lab").write_text(text, encoding="utf-8")
        elif plan["form"] == "jsonl":
            rows = []
            for item in written:
                clip_id = item.clip_id or ids[item.episode, item.start, item.end]
                text = " ".join(plan["texts"][clip_id].split())
                rel = item.path.relative_to(stage).as_posix()
                rows.append(
                    json.dumps(
                        {
                            "file_name": rel,
                            "speaker": plan["folders"][item.name],
                            "language": plan["languages"][item.episode],
                            "text": text,
                            "duration": round(item.duration, 3),
                            "episode": item.episode,
                        },
                        ensure_ascii=False,
                    )
                )
            (stage / "metadata.jsonl").write_text("\n".join(rows) + "\n", encoding="utf-8")
        if plan["rejected"]:
            with (stage / "rejected.tsv").open("w", encoding="utf-8", newline="") as handle:
                writer = csv.writer(handle, delimiter="\t")
                writer.writerow(["role", "episode", "start", "end", "reason", "subtitle", "text"])
                for r in plan["rejected"]:
                    c = r["clip"]
                    writer.writerow(
                        [
                            r["role"],
                            c["episode"],
                            c["start"],
                            c["end"],
                            r["reason"],
                            c["text"],
                            r["text"],
                        ]
                    )
        if cancelled is not None and cancelled():
            raise InterruptedError("Export stopped")
        result = {
            "out": str(out),
            **summarize(written),
            "revision": plan["revision"],
            "rejected": dict(Counter(r["reason"] for r in plan["rejected"])),
        }
        (stage / "export.json").write_text(
            json.dumps(
                {
                    "job": job,
                    "result": result,
                    "files": [str(item.path.relative_to(stage)) for item in written],
                    "characters": plan["folders"],
                    "selection": plan["assigned"],
                }
            ),
            encoding="utf-8",
        )
        # The chosen directory becomes visible only after all of its files are ready.
        _publish_stage(stage, out)
    except BaseException:
        shutil.rmtree(stage, ignore_errors=True)
        raise
    return {**result, "next": str(free_export_folder(Path(plan["workspace"])))}


def _publish_stage(stage: Path, out: Path) -> None:
    """Move `stage` into `out`, retrying briefly on Windows file-handle locks and falling back
    to moving items inside an existing empty `out` folder if `out` itself cannot be removed."""
    import time

    if not out.exists():
        for attempt in range(5):
            try:
                stage.rename(out)
                return
            except PermissionError:
                if attempt == 4:
                    raise
                time.sleep(0.15)
    try:
        out.rmdir()
        stage.rename(out)
        return
    except PermissionError:
        out.mkdir(parents=True, exist_ok=True)
        for entry in sorted(stage.iterdir(), key=lambda p: p.name == "export.json"):
            shutil.move(str(entry), str(out / entry.name))
        shutil.rmtree(stage, ignore_errors=True)

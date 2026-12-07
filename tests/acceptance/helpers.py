"""Plain helpers shared by the acceptance tests (import as `from helpers import ...`)."""
from __future__ import annotations

import csv
import json
import os
import subprocess
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]


def run_cli(*args, env=None, timeout=300, check=False, cwd=None):
    """Run `python -m camrec <args>`; returns CompletedProcess with text output."""
    full_env = dict(os.environ)
    if env:
        full_env.update(env)
    proc = subprocess.run([sys.executable, "-m", "camrec", *map(str, args)], capture_output=True,
                          text=True, env=full_env, timeout=timeout, cwd=cwd)
    if check and proc.returncode != 0:
        raise AssertionError(f"camrec {' '.join(map(str, args))} failed ({proc.returncode}):\n"
                             f"{proc.stdout}\n{proc.stderr}")
    return proc


def write_profile(path: Path, text: str) -> Path:
    path.write_text(text, encoding="utf-8")
    return path


# --------------------------------------------------------------------------- output readers

def recordings_in(root: Path) -> list[Path]:
    """Every recording folder under root (identified by session.json + recording_summary.json)."""
    return sorted(p.parent for p in Path(root).rglob("recording_summary.json")
                  if (p.parent / "session.json").exists())


def summary(rec: Path) -> dict:
    return json.loads((rec / "recording_summary.json").read_text(encoding="utf-8"))


def metadata_rows(rec: Path) -> list[dict]:
    files = sorted(rec.glob("*_metadata.csv"))
    assert files, f"no metadata CSV in {rec}"
    with files[0].open(newline="", encoding="utf-8") as fh:
        return list(csv.DictReader(fh))


def events_jsonl(folder: Path) -> list[dict]:
    path = folder / "events.jsonl"
    assert path.exists(), f"missing {path}"
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


def check_json(path: Path, env=None) -> tuple[int, dict]:
    proc = run_cli("check", path, "--json", env=env)
    return proc.returncode, json.loads(proc.stdout or "{}")

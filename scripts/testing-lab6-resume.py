#!/usr/bin/env python3
"""Продолжить текущую серию ЛР №6, сохранив готовые прогоны."""
import json
from pathlib import Path
import subprocess
import sys
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[1]
profiles = ("steady", "steady-errors10", "steady-errors20", "ramp", "stress")
modes = (("base", "off", "info"), ("trace", "on", "info"), ("debug", "off", "debug"))


def main():
    selection = json.loads((ROOT / ".tools/lab6/comparison-series.json").read_text())
    series = selection["series"]
    finished = set()
    image_ids = set()
    for path in (ROOT / "benchmark-results/lab6").glob("*/run.json"):
        run = json.loads(path.read_text())
        if run.get("series") != series or run.get("status") != "completed":
            continue
        summary_path = path.parent / "summary.json"
        if not summary_path.exists():
            continue
        summary = json.loads(summary_path.read_text())
        if summary.get("quality", {}).get("issues"):
            continue
        finished.add((run.get("profile"), run.get("tracing"), run.get("log_level")))
        image_ids.add(run["comparison"]["images"]["app"])
    lock = json.loads((ROOT / ".tools/lab6/images.json").read_text())
    if image_ids and image_ids != {lock["images"]["app"]["id"]}:
        raise ValueError("Образ приложения отличается от сохранённых прогонов. Не смешиваю разные сборки.")
    subprocess.run([sys.executable, "scripts/lab4-run.py", "check", "--lab6"], cwd=ROOT, check=True)
    remaining = [(profile, mode, trace, level) for profile in profiles for mode, trace, level in modes
                 if (profile, trace, level) not in finished]
    print(f"Серия {series}, осталось прогонов: {len(remaining)}.", flush=True)
    try:
        for profile, mode, trace, level in remaining:
            short = f"resume-{uuid4().hex[:8]}-{profile}-{mode}"
            cmd = [sys.executable, "scripts/lab4-run.py", "run", "--lab6",
                   "--profile", profile, "--tracing", trace, "--log-level", level,
                   "--warmup-seconds", "15", "--measure-seconds", "120", "--grace-seconds", "15",
                   "--series", series, "--batch", series, "--cycle", "1", "--run", short]
            cmd += ["--steps", "1,4,8,16,32,64,128"] if profile == "ramp" else ["--normal", "64"]
            if profile == "stress":
                cmd += ["--stress", "256"]
            print(f"{profile}, {mode}", flush=True)
            subprocess.run(cmd, cwd=ROOT, check=True)
    finally:
        subprocess.run(["make", "monitoring-up"], cwd=ROOT, check=False)


if __name__ == "__main__":
    try:
        main()
    except (OSError, KeyError, ValueError, subprocess.CalledProcessError) as error:
        print(f"Серия остановлена: {error}", file=sys.stderr)
        sys.exit(1)

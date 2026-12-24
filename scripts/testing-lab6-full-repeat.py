#!/usr/bin/env python3
"""Пять профилей и три режима ЛР №6 по одному прогону."""
import json
from datetime import datetime, timezone
from pathlib import Path
import subprocess
import sys
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[1]
profiles = ("steady", "steady-errors10", "steady-errors20", "ramp", "stress")
modes = (("base", "off", "info"), ("trace", "on", "info"), ("debug", "off", "debug"))


def main():
    subprocess.run([sys.executable, "scripts/lab4-run.py", "check", "--lab6"], cwd=ROOT, check=True)
    batch = datetime.now(timezone.utc).strftime("%Y%m%dt%H%M%Sz-") + uuid4().hex[:6]
    selection = ROOT / ".tools/lab6/comparison-series.json"
    selection.parent.mkdir(parents=True, exist_ok=True)
    selection.write_text(json.dumps({"series": batch}) + "\n")
    print(f"Серия {batch}. 15 прогонов, каждый с прогревом 15 с, нагрузкой 120 с и завершением до 15 с.", flush=True)
    try:
        for cycle in range(1, 2):
            for profile in profiles:
                for mode, tracing, level in modes[cycle-1:] + modes[:cycle-1]:
                    run = f"full-{batch}-c{cycle}-{profile}-{mode}"
                    cmd = [sys.executable, "scripts/lab4-run.py", "run", "--lab6",
                           "--profile", profile, "--tracing", tracing, "--log-level", level,
                           "--warmup-seconds", "15", "--measure-seconds", "120", "--grace-seconds", "15",
                           "--series", batch, "--batch", batch, "--cycle", str(cycle), "--run", run]
                    cmd += ["--steps", "1,4,8,16,32,64,128"] if profile == "ramp" else ["--normal", "64"]
                    if profile == "stress":
                        cmd += ["--stress", "256"]
                    print(f"Цикл {cycle}, {profile}, {mode}", flush=True)
                    subprocess.run(cmd, cwd=ROOT, check=True)
    finally:
        subprocess.run(["make", "monitoring-up"], cwd=ROOT, check=False)


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, subprocess.CalledProcessError) as error:
        print(f"Серия остановлена: {error}", file=sys.stderr)
        sys.exit(1)

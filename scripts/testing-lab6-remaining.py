#!/usr/bin/env python3
"""Пять циклов коротких замеров оставшихся профилей ЛР №6."""
import argparse
from datetime import datetime, timezone
import json
from pathlib import Path
import signal
import subprocess
import sys
import time
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[1]
ORDERS = (("base", "trace", "debug"), ("trace", "debug", "base"),
          ("debug", "base", "trace"), ("base", "debug", "trace"),
          ("trace", "base", "debug"))
MODES = {"base": ("off", "info"), "trace": ("on", "info"), "debug": ("off", "debug")}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--normal", type=int, default=64)
    parser.add_argument("--stress", type=int, default=256)
    parser.add_argument("--steps", default="16,64,128")
    parser.add_argument("--port", type=int, default=18440)
    args = parser.parse_args()
    try:
        steps = [int(x) for x in args.steps.split(",")]
        from lab4lib.profiles import remaining_plan
        plan = remaining_plan(args.normal, args.stress, steps)
    except ValueError as error:
        parser.error(str(error))
    subprocess.run([sys.executable, "scripts/lab4-run.py", "check", "--lab6"], cwd=ROOT, check=True)
    batch = datetime.now(timezone.utc).strftime("%Y%m%dt%H%M%Sz-") + uuid4().hex[:6]
    deadline = time.monotonic() + 40 * 60
    print(f"Пакет {batch}. 5 циклов × 3 режима. Каждый запуск содержит 4 профиля. "
          f"Расписание одного запуска: {plan['duration_seconds']} с. "
          "Лимит серии 40 минут, включая подготовку. На сохранение оставлено 45 секунд.", flush=True)
    try:
        for cycle, order in enumerate(ORDERS, 1):
            for mode in order:
                # Avoid starting a run that cannot fit even its load schedule.
                remaining = deadline - time.monotonic() - 45
                if remaining < plan["duration_seconds"]:
                    raise TimeoutError("Не осталось времени на следующий замер.")
                tracing, level = MODES[mode]
                run = f"rem-{batch}-c{cycle:02d}-{mode}"
                print(f"\nЦикл {cycle}/5, {mode}, RUN=lab6-{run}", flush=True)
                command = [sys.executable, "scripts/lab4-run.py", "run", "--lab6",
                           "--profile", "lab6-remaining", "--normal", str(args.normal),
                           "--stress", str(args.stress), "--steps", args.steps,
                           "--tracing", tracing, "--log-level", level, "--port", str(args.port),
                           "--batch", batch, "--cycle", str(cycle), "--series", f"{batch}-c{cycle:02d}",
                           "--run", run]
                process = subprocess.Popen(command, cwd=ROOT)
                try:
                    code = process.wait(timeout=max(1, deadline - time.monotonic() - 45))
                except (TimeoutError, subprocess.TimeoutExpired):
                    process.send_signal(signal.SIGINT)
                    process.wait()  # Let the runner export and stop its containers.
                    raise TimeoutError("Лимит времени достигнут. Текущий запуск остановлен и сохранён.")
                except KeyboardInterrupt:
                    process.send_signal(signal.SIGINT)
                    process.wait()
                    raise
                if code:
                    raise RuntimeError(f"Запуск lab6-{run} завершился с кодом {code}.")
                summary = json.loads((ROOT / "benchmark-results/lab6" / ("lab6-" + run) / "summary.json").read_text())
                if summary.get("quality", {}).get("issues") or summary.get("counts", {}).get("unexpected_error"):
                    print("Внимание: есть проблемы качества или неожиданные ошибки запросов. "
                          "Проверьте summary.json перед сравнением.", flush=True)
    finally:
        subprocess.run(["make", "monitoring-up"], cwd=ROOT, check=False)
    print(f"Пакет {batch} завершён.")


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, RuntimeError, subprocess.CalledProcessError, KeyboardInterrupt) as error:
        print(f"Серия остановлена: {error}", file=sys.stderr)
        sys.exit(1)

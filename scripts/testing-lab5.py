#!/usr/bin/env python3
"""Run the isolated Lab 5 stand without sourcing .env or printing secrets."""
import argparse
import os
from pathlib import Path
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]
COMPOSE = ["docker", "compose", "--profile", "*", "-f", "docker-compose.testing-lab5.yaml"]
RESULTS = ROOT / "allure-results-lab5"


def run(args, *, check=True):
    return subprocess.run(args, cwd=ROOT, check=check).returncode


def report():
    if not any(RESULTS.glob("*-result.json")):
        print("Результатов ЛР5 пока нет; отчёт не создан.", file=sys.stderr)
        return 1
    return run(COMPOSE + ["run", "--rm", "--no-deps", "test-runner",
        "/opt/allure/node_modules/.bin/allure", "generate", "/workspace/allure-results-lab5",
        "--clean", "--output", "/workspace/allure-report-lab5", "--lang", "ru",
        "--name", "MyPills — ЛР5 BDD"], check=False)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=["check", "up", "gui", "test", "report", "down", "clean"])
    action = parser.parse_args().action
    os.environ.setdefault("TEST_UID", str(os.getuid()))
    os.environ.setdefault("TEST_GID", str(os.getgid()))
    # Teardown must also work if Gmail credentials have already been removed.
    if action in ("down", "clean"):
        for key in ("DB_PASSWORD", "SECRET_KEY", "SMTP_USERNAME", "SMTP_PASSWORD", "SMTP_FROM"):
            if not os.environ.get(key):
                os.environ[key] = "unused-for-teardown"
        return run(COMPOSE + ["down"] + (["--volumes"] if action == "clean" else []))
    run(COMPOSE + ["config", "--quiet"])
    if action == "check":
        return 0
    if action in ("up", "gui", "test"):
        services = ["db", "migrate", "app"] + (["gui"] if action == "gui" else [])
        run(COMPOSE + ["up", "--build", "--detach", "--wait"] + services)
    if action in ("up", "gui"):
        address = subprocess.check_output(COMPOSE + ["port", "app", "8080"], cwd=ROOT, text=True).strip()
        print("API: http://" + address)
        if action == "gui":
            address = subprocess.check_output(COMPOSE + ["port", "gui", "5173"], cwd=ROOT, text=True).strip()
            print("GUI: http://" + address)
        return 0
    RESULTS.mkdir(exist_ok=True)
    if action == "test":
        # Only this lab's last run; reports from previous labs remain intact.
        for previous in RESULTS.glob("*-result.json"):
            previous.unlink()
        status = run(COMPOSE + ["run", "--rm", "--build", "--no-deps", "test-runner",
            "go", "test", "-tags=lab5", "-count=1", "-timeout=20m", "-v", "./src/internal/e2e"], check=False)
        report_status = report()
        return status or report_status
    return report()


if __name__ == "__main__":
    try:
        sys.exit(main())
    except subprocess.CalledProcessError as error:
        sys.exit(error.returncode)

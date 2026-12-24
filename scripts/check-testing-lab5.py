#!/usr/bin/env python3
"""Check auth with a disposable PostgreSQL and a captured sender, without Gmail."""
import os
from pathlib import Path
import secrets
import subprocess
import sys
import time
import uuid

ROOT = Path(__file__).resolve().parents[1]
name = "mypills-testing-lab5-check-" + uuid.uuid4().hex[:12]
env = dict(os.environ)
env["POSTGRES_PASSWORD"] = secrets.token_urlsafe(32)
started = False
try:
    subprocess.run(["docker", "run", "--detach", "--rm", "--name", name,
        "--env", "POSTGRES_PASSWORD", "--env", "POSTGRES_USER=mypills_lab5",
        "--env", "POSTGRES_DB=mypills_testing_lab5", "--publish", "127.0.0.1::5432",
        "--mount", f"type=bind,src={ROOT / 'src/internal/infra/postgres/init/init.sql'},dst=/docker-entrypoint-initdb.d/01-schema.sql,readonly",
        "postgres:16-alpine"], env=env, check=True, stdout=subprocess.DEVNULL)
    started = True
    for _ in range(120):
        ready = subprocess.run(["docker", "exec", name, "pg_isready", "-h", "127.0.0.1", "-U", "mypills_lab5", "-d", "mypills_testing_lab5"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        if ready.returncode == 0:
            break
        time.sleep(0.5)
    else:
        raise RuntimeError("temporary PostgreSQL did not become ready")
    port = subprocess.check_output(["docker", "port", name, "5432/tcp"], text=True).strip().rsplit(":", 1)[1]
    # Prove migration idempotence against an already initialized schema.
    for _ in range(2):
        with (ROOT / "src/internal/infra/postgres/migrations/005_auth.sql").open("rb") as migration:
            subprocess.run(["docker", "exec", "--interactive", name, "psql", "-U", "mypills_lab5", "-d", "mypills_testing_lab5", "-v", "ON_ERROR_STOP=1"], stdin=migration, check=True, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
    env.update(DB_HOST="127.0.0.1", DB_PORT=port, DB_USER="mypills_lab5", DB_PASSWORD=env["POSTGRES_PASSWORD"], DB_NAME="mypills_testing_lab5")
    # Never use the user's actual SMTP credentials in this local check.
    env["GOCACHE"] = str(ROOT / ".tools/testing-lab5/go-cache")
    env["ALLURE_RESULTS_DIR"] = str(ROOT / ".tools/testing-lab5/local-results")
    result = subprocess.run(["go", "test", "-race", "-tags=lab5integration", "-count=1", "-timeout=5m", "-v", "./src/cmd/app"], cwd=ROOT, env=env)
    sys.exit(result.returncode)
except (subprocess.CalledProcessError, RuntimeError) as error:
    print("Lab5 local verification failed: " + (str(error) if isinstance(error, RuntimeError) else "a subprocess failed"), file=sys.stderr)
    sys.exit(1)
finally:
    if started:
        subprocess.run(["docker", "rm", "--force", "--volumes", name], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

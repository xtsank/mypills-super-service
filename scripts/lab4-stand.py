#!/usr/bin/env python3
"""Prepare and inspect the isolated Lab4 stand; no load scenarios are run here."""

import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import runpy
import socket
import subprocess
import sys
import time
from datetime import datetime, timezone
from urllib.parse import urlencode
from urllib.request import urlopen


ROOT = Path(__file__).resolve().parents[1]
LAB6 = os.getenv("LAB6_EXPERIMENT") == "1"
COMPOSE = ROOT / ("docker-compose.testing-lab6.yaml" if LAB6 else "docker-compose.lab4.yaml")
RUNS = ROOT / ("benchmark-results/lab6" if LAB6 else "benchmark-results/lab4")
LOCK = ROOT / (".tools/lab6/images.json" if LAB6 else ".tools/lab4/images.json")
IMAGES = {
    "db": "postgres:16.13-alpine",
    "k6": "grafana/k6:1.6.1",
    "prometheus": "prom/prometheus:v3.8.0",
    "cadvisor": "ghcr.io/google/cadvisor:0.55.1",
}


def command(*args, capture=False):
    result = subprocess.run(args, cwd=ROOT, check=True, text=True,
                            stdout=subprocess.PIPE if capture else None)
    return result.stdout.strip() if capture else None


def save(path, data):
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n")


def hashes(paths, exclude_allure=False):
    files = []
    for path in paths:
        files.extend(p for p in path.rglob("*") if p.is_file() and "__pycache__" not in p.parts
                     and not (exclude_allure and "allure-results" in p.parts)) if path.is_dir() else files.append(path)
    return {str(p.relative_to(ROOT)): hashlib.sha256(p.read_bytes()).hexdigest()
            for p in sorted(set(files))}


def source_hashes():
    return hashes([ROOT / name for name in (
        "src", "docs/openapi", "docs/swagger", "go.mod", "go.sum", "Dockerfile.lab4")], exclude_allure=LAB6)


def topology():
    rows = json.loads(command("lscpu", "-J", "-e=CPU,CORE,SOCKET,ONLINE", capture=True))["cpus"]
    groups = {}
    for row in rows:
        if row.get("online") in (False, "no"):
            continue
        groups.setdefault((int(row["socket"]), int(row["core"])), []).append(int(row["cpu"]))
    cores = [sorted(group) for _, group in sorted(groups.items())]
    if len(cores) < 6:
        raise ValueError("Для выбранной схемы нужны 6 физических ядер, включая ядро ОС.")
    return {
        "app": [cores[0][0]], "db": [cores[1][0]], "k6": cores[2],
        "monitor": cores[3] + cores[4],
        "reserved": cores[0][1:] + cores[1][1:] + [cpu for group in cores[5:] for cpu in group],
        "physical_cores": cores,
    }


def preflight():
    info = json.loads(command("docker", "info", "--format", "{{json .}}", capture=True))
    command("docker", "compose", "version")
    if info.get("OSType") != "linux" or "rootless" in str(info.get("SecurityOptions")):
        raise ValueError("Стенд рассчитан на локальный rootful Docker в Linux.")
    if info.get("Name") != socket.gethostname():
        raise ValueError("Docker должен работать на этой машине: проверяются локальные CPU и пути.")
    for flag in ("MemoryLimit", "SwapLimit", "CPUSet", "CpuCfsQuota"):
        if not info.get(flag):
            raise ValueError(f"Docker не поддерживает требуемое ограничение: {flag}")
    cpu = topology()
    memory = dict(line.split(":", 1) for line in Path("/proc/meminfo").read_text().splitlines())
    available = int(memory["MemAvailable"].split()[0]) * 1024
    minimum = (2 if LAB6 else 3) * 1024**3
    if available < minimum:
        raise ValueError(f"Доступно {available // 1024**2} МиБ RAM, для стенда нужно не менее "
                         f"{minimum // 1024**2} МиБ.")
    if LAB6:
        swap_free = int(memory["SwapFree"].split()[0])
        if int(memory["SwapTotal"].split()[0]) and swap_free < 128 * 1024:
            print("Предупреждение: почти весь swap занят. Закройте лишние приложения, "
                  "если система испытывает нехватку памяти.", file=sys.stderr)
    # Mount sources are checked by Docker on up, including restricted /var/lib/docker.
    for path in ("/dev/kmsg", "/dev/disk"):
        if not Path(path).exists():
            raise ValueError(f"На хосте отсутствует обязательный путь cAdvisor: {path}")
    return info, cpu, available


def inspect_image(ref):
    return json.loads(command("docker", "image", "inspect", ref, capture=True))[0]


def build():
    preflight()
    inputs = source_hashes()
    tag = "mypills-testing-lab6:prepared" if LAB6 else "mypills-lab4:prepared"
    command("docker", "build", "-f", "Dockerfile.lab4", "-t", tag, ".")
    images = {"app": {"ref": tag, "id": inspect_image(tag)["Id"]}}
    for service, ref in IMAGES.items():
        try:
            image = inspect_image(ref)
        except subprocess.CalledProcessError:
            command("docker", "pull", ref)
            image = inspect_image(ref)
        # Keep a content-addressed reference, so later registry changes cannot change the stand.
        images[service] = {"ref": image["RepoDigests"][0], "id": image["Id"], "version_tag": ref}
    if inputs != source_hashes():
        raise ValueError("Исходники изменились во время сборки; повторите build.")
    LOCK.parent.mkdir(parents=True, exist_ok=True)
    save(LOCK, {"images": images, "source_hashes": inputs,
                "fixture_date": datetime.now(timezone.utc).strftime("%Y-%m-%d")})
    print(f"Образы подготовлены и зафиксированы: {LOCK.relative_to(ROOT)}")


def directory(run):
    if not run or not re.fullmatch(r"[a-z0-9][a-z0-9-]{0,59}", run):
        raise ValueError("Укажите --run: до 60 символов a-z, 0-9 и дефис.")
    return RUNS / run


def initialize(run, port, k6_memory_mib=768):
    if not isinstance(k6_memory_mib, int) or k6_memory_mib < 64:
        raise ValueError("Память k6 должна быть целым числом МиБ не меньше 64.")
    info, cpu, available = preflight()
    lock = json.loads(LOCK.read_text())
    if lock["source_hashes"] != source_hashes():
        raise ValueError("Исходники отличаются от подготовленной сборки; сначала build.")
    out = directory(run)
    if out.exists():
        raise ValueError("Такой run уже существует; для независимого запуска нужно новое имя.")
    if not 1024 <= port <= 65533:
        raise ValueError("Начальный порт должен быть в диапазоне 1024–65533.")
    for number in range(port, port + 2):
        with socket.socket() as sock:
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            sock.bind(("127.0.0.1", number))
    tag = f"mypills-lab4:{run}"
    # Tag the immutable ID rather than a potentially moved 'prepared' tag.
    command("docker", "image", "tag", lock["images"]["app"]["id"], tag)
    out.mkdir(parents=True)
    (out / "results").mkdir()
    env = {
        "LAB4_APP_IMAGE": tag, "LAB4_API_PORT": str(port),
        **({"LAB6_LOG_LEVEL": os.getenv("LAB6_LOG_LEVEL", "info"), "LAB6_OTEL_ENDPOINT": "http://lab6-tempo:4318" if os.getenv("LAB6_TRACING") == "on" else ""} if LAB6 else {}),
        "LAB4_PROMETHEUS_PORT": str(port + 1),
        "LAB4_GRAFANA_PORT": str(runpy.run_path(str(ROOT / "scripts/monitoring.py"))["grafana_port"]()),
        "LAB4_DOCKER_ROOT": info["DockerRootDir"],
        "LAB4_RESULTS_DIR": str(out / "results"),
        "LAB4_PROMETHEUS_CONFIG": str(out / "prometheus.yml"),
        "LAB4_UID": str(os.getuid()), "LAB4_GID": str(os.getgid()),
        "LAB4_K6_MEMORY": f"{k6_memory_mib}m",
    }
    for service in IMAGES:
        env[f"LAB4_{service.upper()}_IMAGE"] = lock["images"][service]["ref"]
    for group in ("app", "db", "k6", "monitor"):
        env[f"LAB4_{group.upper()}_CPUS"] = ",".join(map(str, cpu[group]))
    # Compose env-file single quotes preserve paths containing spaces, '$' and '#'.
    if any("'" in value or "\n" in value for value in env.values()):
        raise ValueError("Пути не должны содержать одинарную кавычку или перенос строки.")
    (out / "stand.env").write_text("".join(f"{key}='{value}'\n" for key, value in env.items()))
    (out / "prometheus.yml").write_text((ROOT / ("lab6/monitoring/testing-prometheus.yml" if LAB6 else "lab4/monitoring/prometheus.yml")).read_text().replace("@RUN_ID@", run))
    save(out / "stand.json", {
        "run": run, "project": f"mypills-lab4-{run}", "env": env,
        "created_utc": datetime.now(timezone.utc).isoformat(),
        "commit": command("git", "rev-parse", "HEAD", capture=True),
        "images": {name: lock["images"][name] for name in ("app", *IMAGES)},
        "source_hashes": lock["source_hashes"],
        "config_hashes": hashes([COMPOSE, Path(__file__).resolve(), ROOT / "lab4", ROOT / "scripts/lab4-run.py",
                                  ROOT / "scripts/lab4lib", ROOT / "tests/fixtures/e2e_seed.sql"] + ([ROOT / "lab6/monitoring/testing-prometheus.yml"] if LAB6 else [])),
        "cpu": cpu, "available_memory_bytes": available,
        "docker": {key: info[key] for key in ("ServerVersion", "CgroupVersion", "Driver", "NCPU", "MemTotal", "DockerRootDir")},
    })
    print(f"RUN={run}\nAPI=http://127.0.0.1:{port}\nPrometheus=http://127.0.0.1:{port+1}"
          f"\nОбщая Grafana=http://127.0.0.1:{env['LAB4_GRAFANA_PORT']}/d/mypills-lab4-live")


def compose(run, *args, capture=False, log=None):
    out = directory(run)
    state = json.loads((out / "stand.json").read_text())
    # Keep ambient LAB4_* and COMPOSE_* variables from overriding the frozen env-file.
    env = {key: value for key, value in os.environ.items()
           if not key.startswith(("LAB4_", "COMPOSE_")) and key not in ("LAB6_LOG_LEVEL", "LAB6_OTEL_ENDPOINT")}
    cmd = [
        "docker", "compose", "--env-file", str(out / "stand.env"),
        "-p", state["project"], "-f", str(COMPOSE), *args,
    ]
    if log is not None:
        with log.open("w") as output:
            process = subprocess.Popen(cmd, cwd=ROOT, env=env, text=True,
                                       stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
            try:
                for line in process.stdout:
                    output.write(line)
                    output.flush()
                    print(line, end="", flush=True)
                code = process.wait()
                if code:
                    raise subprocess.CalledProcessError(code, cmd)
            finally:
                process.stdout.close()
                if process.poll() is None:
                    process.terminate()
                    process.wait(timeout=15)
        return
    result = subprocess.run(cmd, cwd=ROOT, env=env, check=True, text=True,
        stdout=subprocess.PIPE if capture else None)
    return result.stdout.strip() if capture else None


def validate_inputs(state):
    for key in ("source_hashes", "config_hashes"):
        if hashes([ROOT / name for name in state[key]]) != state[key]:
            raise ValueError("Входные файлы изменены после init; создайте новое окружение.")
    template = (ROOT / ("lab6/monitoring/testing-prometheus.yml" if LAB6 else "lab4/monitoring/prometheus.yml")).read_text().replace("@RUN_ID@", state["run"])
    if Path(state["env"]["LAB4_PROMETHEUS_CONFIG"]).read_text() != template:
        raise ValueError("Конфигурация Prometheus отличается от зафиксированного шаблона.")
    for service, image in state["images"].items():
        ref = state["env"][f"LAB4_{service.upper()}_IMAGE"]
        if inspect_image(ref)["Id"] != image["id"]:
            raise ValueError(f"Образ {service} изменился после init.")


def fetch(url):
    with urlopen(url, timeout=5) as response:
        return json.load(response)


def query(state, expression):
    url = f"http://127.0.0.1:{state['env']['LAB4_PROMETHEUS_PORT']}/api/v1/query?"
    data = fetch(url + urlencode({"query": expression}))
    if data.get("status") != "success":
        raise ValueError(f"Ошибка Prometheus: {data}")
    return data["data"]["result"]


def annotate(state, text, phase, timestamp):
    # Live dashboard markers come from the k6 origin metric; retain actual events as artifacts.
    event = {"time": round(timestamp * 1000), "text": text,
             "tags": [f"run:{state['run']}", f"phase:{phase}"]}
    with (directory(state["run"]) / "annotations.jsonl").open("a") as output:
        output.write(json.dumps(event, ensure_ascii=False) + "\n")
    return event


def verify(run):
    out = directory(run)
    state = json.loads((out / "stand.json").read_text())
    validate_inputs(state)
    # Short readiness/resource checks only: this does not generate user load.
    # cgroup v2 io.stat can be empty until the process actually writes to disk.
    # Materialize its device counters using a tiny fsynced temporary file.
    compose(run, "exec", "-T", "app", "sh", "-ec",
            'probe=$(mktemp /tmp/lab4-io.XXXXXX); trap \'rm -f "$probe"\' EXIT; '
            'dd if=/dev/zero of="$probe" bs=65536 count=1 conv=fsync 2>/dev/null')
    checks = {"api_ready": False, "grafana": False, "targets": False}
    for _ in range(30):
        try:
            with urlopen(f"http://127.0.0.1:{state['env']['LAB4_API_PORT']}/ready", timeout=3) as response:
                checks["api_ready"] = response.status == 200
            checks["grafana"] = fetch(f"http://127.0.0.1:{state['env']['LAB4_GRAFANA_PORT']}/api/health")["database"] == "ok"
            checks["dashboard"] = fetch(f"http://127.0.0.1:{state['env']['LAB4_GRAFANA_PORT']}/api/dashboards/uid/mypills-lab4-live")["dashboard"]["uid"] == "mypills-lab4-live"
            checks["targets"] = len(query(state, 'up{job=~"mypills-api|cadvisor|prometheus"} == 1')) == 3
            remote = fetch(f"http://127.0.0.1:{state['env']['LAB4_GRAFANA_PORT']}"
                           "/api/datasources/proxy/uid/lab4-prometheus/api/v1/query?" +
                           urlencode({"query": f'up{{job="mypills-api",run_id="{run}"}} == 1'}))
            checks["shared_metrics"] = bool(remote["data"]["result"])
            if all(checks.values()):
                break
        except (OSError, ValueError):
            pass
        time.sleep(2)
    selector = f'container_label_com_docker_compose_project="{state["project"]}"'
    metrics = {}
    for attempt in range(10):
        for service in ("app", "db"):
            label = selector + f',container_label_com_docker_compose_service="{service}"'
            for name in ("container_cpu_usage_seconds_total", "container_memory_working_set_bytes",
                         "container_fs_reads_bytes_total", "container_fs_writes_bytes_total",
                         "container_network_receive_bytes_total", "container_network_transmit_bytes_total"):
                result = query(state, f"{name}{{{label}}}")
                metrics[f"{service}:{name}"] = result
                values = [float(item["value"][1]) for item in result]
                checks[f"{service}:{name}"] = bool(values) and all(value >= 0 for value in values)
                if name in ("container_cpu_usage_seconds_total", "container_memory_working_set_bytes"):
                    checks[f"{service}:{name}"] = checks[f"{service}:{name}"] and any(value > 0 for value in values)
        if all(checks.values()):
            break
        if attempt < 9:
            time.sleep(2)
    containers = json.loads(command("docker", "inspect", *compose(run, "ps", "-q", capture=True).split(), capture=True))
    configured = json.loads(compose(run, "config", "--format", "json", capture=True))["services"]
    actual = []
    checks["container_count"] = len(containers) == 4
    for container in containers:
        service = container["Config"]["Labels"]["com.docker.compose.service"]
        host = container["HostConfig"]
        expected = configured[service]
        checks[f"{service}:cpuset"] = host["CpusetCpus"] == str(expected.get("cpuset", ""))
        checks[f"{service}:restart"] = host["RestartPolicy"]["Name"] == "no"
        checks[f"{service}:alive"] = container["State"]["Running"] and not container["State"]["OOMKilled"]
        checks[f"{service}:image"] = container["Image"] == state["images"][service]["id"]
        checks[f"{service}:memory_limit"] = (host["Memory"] == int(expected.get("mem_limit", 0))
                                             and host["MemorySwap"] == int(expected.get("memswap_limit", 0)))
        quota = float(expected.get("cpus", 0))
        checks[f"{service}:cpu_limit"] = host["NanoCpus"] == int(quota * 10**9)
        actual.append({"service": service, "image_id": container["Image"],
                       "cpuset": host["CpusetCpus"], "memory": host["Memory"],
                       "nano_cpus": host["NanoCpus"], "restart_count": container["RestartCount"]})
    save(out / "verification.json", {"checks": checks, "metrics": metrics, "containers": actual,
                                    "io_probe_bytes": 65536})
    for name, ok in checks.items():
        print(f"{'OK' if ok else 'FAIL'} {name}")
    if not all(checks.values()):
        raise ValueError("Стенд не прошёл проверку; подробности в verification.json.")


def prepare_users(run, users, day=None):
    out = directory(run)
    state = json.loads((out / "stand.json").read_text())
    validate_inputs(state)
    if (out / "preparation-started.json").exists():
        raise ValueError("Подготовка уже запускалась; используйте новый run с пустой БД.")
    day = day or state["created_utc"][:10]
    save(out / "preparation-started.json", {"users": users, "date": day})
    # Keep setup failures visible after the ephemeral generator has been removed.
    compose(run, "run", "--rm", "--no-deps", "-e", f"LAB4_USERS={users}",
            "-e", f"LAB4_DATE={day}", "k6", "run", "/scripts/prepare.js", log=out / "preparation.log")
    fixture = json.loads((out / "results/users.json").read_text())
    if len(fixture["users"]) != users:
        raise ValueError("Подготовлено неверное число пользователей.")
    save(out / "preparation.json", {"users": users, "date": fixture["date"],
                                  "fixture_sha256": hashlib.sha256((out / "results/users.json").read_bytes()).hexdigest()})


def smoke(run, percent, vus, iterations, pause_scale):
    out = directory(run)
    state = json.loads((out / "stand.json").read_text())
    validate_inputs(state)
    fixture = json.loads((out / "results/users.json").read_text())
    preparation = json.loads((out / "preparation.json").read_text())
    if hashlib.sha256((out / "results/users.json").read_bytes()).hexdigest() != preparation["fixture_sha256"]:
        raise ValueError("Данные пользователей изменились после подготовки.")
    if len(fixture["users"]) < vus:
        raise ValueError("Недостаточно отдельных аккаунтов; подготовьте новый run с --users N.")
    name = f"smoke-errors{percent}-vus{vus}"
    if (out / f"{name}-started.json").exists():
        raise ValueError("Этот smoke уже запускался; используйте новый run.")
    test_id = f"{run}-{name}"
    started_at = time.time()
    annotate(state, f"Начало smoke: {vus} VU, ошибки {percent}%, паузы ×{pause_scale}", "smoke", started_at)
    save(out / f"{name}-started.json", {"error_percent": percent, "vus": vus,
                                      "iterations_per_vu": iterations, "pause_scale": pause_scale,
                                      "seed": 20261124, "test_id": test_id, "started_unix": started_at,
                                      "purpose": "functional smoke, not performance measurement"})
    try:
        compose(run, "run", "--rm", "--name", state["project"] + "-smoke", "--no-deps", "-e", f"LAB4_ERROR_PERCENT={percent}",
            "-e", f"LAB4_SMOKE_VUS={vus}", "-e", f"LAB4_SMOKE_ITERATIONS={iterations}",
            "-e", f"LAB4_PAUSE_SCALE={pause_scale}", "-e", f"LAB4_SMOKE_OUTPUT=/results/{name}",
            "k6", "run", "--tag", f"run_id={run}", "--tag", f"test_id={test_id}",
            "--out", "experimental-prometheus-rw", "--out", f"json=/results/{name}-samples.jsonl", "/scripts/smoke.js")
    finally:
        ended_at = time.time()
        save(out / f"{name}-ended.json", {"test_id": test_id, "ended_unix": ended_at})
        annotate(state, "Окончание smoke (включая остановку при ошибке)", "smoke", ended_at)
    # Cross-check actual business traffic and session mix, including status codes and pauses.
    counts = {"sessions": {}, "business": 0, "injected": 0, "expected_errors": {}, "unexpected": 0}
    with (out / f"results/{name}-samples.jsonl").open() as samples:
        for line in samples:
            sample = json.loads(line)
            if sample["type"] != "Point":
                continue
            metric, data = sample["metric"], sample["data"]
            value, tags = data["value"], data["tags"] or {}
            if metric == "lab4_sessions_finished":
                kind = tags["kind"]
                counts["sessions"][kind] = counts["sessions"].get(kind, 0) + value
            elif metric == "lab4_business_operations":
                counts["business"] += value
            elif metric == "lab4_injected_operations":
                counts["injected"] += value
            elif metric == "lab4_requests":
                if tags["outcome"] == "expected_error":
                    op = tags["operation"]
                    counts["expected_errors"][op] = counts["expected_errors"].get(op, 0) + value
                elif tags["outcome"] == "unexpected_error":
                    counts["unexpected"] += value
    counts["actual_error_percent"] = 100 * counts["injected"] / counts["business"] if counts["business"] else None
    counts["target_error_percent"] = percent
    expected = 3 * vus * iterations
    if counts["business"] != expected or counts["unexpected"]:
        raise ValueError("Smoke: не все бизнес-действия успешно завершены.")
    if iterations % 10 == 0 and counts["sessions"] != {
            "browse": vus * iterations * 0.5, "recommend": vus * iterations * 0.3, "write": vus * iterations * 0.2}:
        raise ValueError("Smoke: нарушена смесь сессий.")
    if counts["injected"] != vus * ((3 * iterations) // (100 // percent) if percent else 0):
        raise ValueError("Smoke: неверная доля подставленных операций.")
    save(out / f"results/{name}-verification.json", counts)
    print(json.dumps(counts, ensure_ascii=False, indent=2))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("check", "build", "init", "up", "verify", "prepare", "smoke", "down"))
    parser.add_argument("--run")
    parser.add_argument("--port", type=int, default=18440, help="API port; Prometheus +1; shared Grafana on 3000")
    parser.add_argument("--users", type=int, default=1, help="Separate accounts prepared for VUs (1..2000)")
    parser.add_argument("--k6-memory-mib", type=int, default=768, help="Generator memory limit in MiB")
    parser.add_argument("--error-percent", type=int, choices=(0, 10, 20), default=0)
    parser.add_argument("--vus", type=int, default=1, help="Concurrent smoke VUs")
    parser.add_argument("--iterations", type=int, default=20, help="Smoke sessions per VU (1..100)")
    parser.add_argument("--pause-scale", type=float, default=0.05, help="Smoke-only multiplier; 1 means real 1–3s pauses")
    args = parser.parse_args()
    if not 1 <= args.users <= 2000 or not 1 <= args.vus <= 512 or not 1 <= args.iterations <= 100:
        parser.error("users must be 1..2000; smoke vus 1..512; iterations 1..100")
    if not 0 < args.pause_scale <= 10:
        parser.error("pause-scale must be in (0, 10]")
    if args.action == "check":
        info, cpu, available = preflight()
        print(json.dumps({"cpu": cpu, "available_memory_bytes": available,
                          "docker_version": info["ServerVersion"]}, indent=2))
    elif args.action == "build":
        build()
    elif args.action == "init":
        initialize(args.run or datetime.now(timezone.utc).strftime("%Y%m%dt%H%M%Sz"), args.port, args.k6_memory_mib)
    elif args.action == "up":
        out = directory(args.run)
        state = json.loads((out / "stand.json").read_text())
        preflight()
        validate_inputs(state)
        if (out / "started.json").exists():
            raise ValueError("Это окружение уже запускалось; создайте новый run. Для проверки используйте verify.")
        compose(args.run, "--profile", "load", "config", "--quiet")
        config = compose(args.run, "--profile", "load", "config", capture=True)
        config = re.sub(r'(?m)^(\s*(?:POSTGRES_PASSWORD|DB_PASSWORD|SECRET_KEY|GF_SECURITY_ADMIN_PASSWORD):).*$',
                        r'\1 "<redacted>"', config)
        (out / "compose.yaml").write_text(config + "\n")
        save(out / "started.json", {"started_utc": datetime.now(timezone.utc).isoformat()})
        try:
            monitoring = runpy.run_path(str(ROOT / "scripts/monitoring.py"))
            monitoring["ensure_lab4_monitoring"](args.run, int(state["env"]["LAB4_GRAFANA_PORT"]))
            compose(args.run, "up", "-d", "--no-build", "--pull", "never", "--wait", "--wait-timeout", "120")
            monitoring["connect_lab4_live"](state["project"], args.run)
            compose(args.run, "run", "--rm", "--no-deps", "k6", "version")
            verify(args.run)
        except (OSError, subprocess.CalledProcessError, ValueError, KeyboardInterrupt):
            try:
                (out / "startup.log").write_text(compose(args.run, "logs", "--no-color", capture=True) + "\n")
            finally:
                compose(args.run, "stop")
            raise
    elif args.action == "verify":
        verify(args.run)
    elif args.action == "prepare":
        prepare_users(args.run, args.users)
    elif args.action == "smoke":
        smoke(args.run, args.error_percent, args.vus, args.iterations, args.pause_scale)
    elif args.action == "down":
        compose(args.run, "--profile", "load", "down", "--volumes")


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, subprocess.CalledProcessError) as error:
        print(f"Ошибка: {error}", file=sys.stderr)
        sys.exit(1)

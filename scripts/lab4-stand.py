#!/usr/bin/env python3
"""Prepare and inspect the isolated Lab4 stand; no load scenarios are run here."""

import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import socket
import subprocess
import sys
import time
from datetime import datetime, timezone
from urllib.parse import urlencode
from urllib.request import urlopen


ROOT = Path(__file__).resolve().parents[1]
COMPOSE = ROOT / "docker-compose.lab4.yaml"
RUNS = ROOT / "benchmark-results/lab4"
LOCK = ROOT / ".tools/lab4/images.json"
IMAGES = {
    "db": "postgres:16.13-alpine",
    "k6": "grafana/k6:1.6.1",
    "prometheus": "prom/prometheus:v3.8.0",
    "grafana": "grafana/grafana:12.3.3",
    "cadvisor": "ghcr.io/google/cadvisor:0.55.1",
}


def command(*args, capture=False):
    result = subprocess.run(args, cwd=ROOT, check=True, text=True,
                            stdout=subprocess.PIPE if capture else None)
    return result.stdout.strip() if capture else None


def save(path, data):
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n")


def hashes(paths):
    files = []
    for path in paths:
        files.extend(p for p in path.rglob("*") if p.is_file()) if path.is_dir() else files.append(path)
    return {str(p.relative_to(ROOT)): hashlib.sha256(p.read_bytes()).hexdigest()
            for p in sorted(set(files))}


def source_hashes():
    return hashes([ROOT / name for name in (
        "src", "docs/openapi", "docs/swagger", "go.mod", "go.sum", "Dockerfile.lab4")])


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
    if available < 3 * 1024**3:
        raise ValueError("Для проверочного стенда нужно не менее 3 ГиБ доступной RAM.")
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
    command("docker", "build", "-f", "Dockerfile.lab4", "-t", "mypills-lab4:prepared", ".")
    images = {"app": {"ref": "mypills-lab4:prepared", "id": inspect_image("mypills-lab4:prepared")["Id"]}}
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
    save(LOCK, {"images": images, "source_hashes": inputs})
    print(f"Образы подготовлены и зафиксированы: {LOCK.relative_to(ROOT)}")


def directory(run):
    if not run or not re.fullmatch(r"[a-z0-9][a-z0-9-]{0,59}", run):
        raise ValueError("Укажите --run: до 60 символов a-z, 0-9 и дефис.")
    return RUNS / run


def initialize(run, port):
    info, cpu, available = preflight()
    lock = json.loads(LOCK.read_text())
    if lock["source_hashes"] != source_hashes():
        raise ValueError("Исходники отличаются от подготовленной сборки; сначала build.")
    out = directory(run)
    if out.exists():
        raise ValueError("Такой run уже существует; для независимого запуска нужно новое имя.")
    if not 1024 <= port <= 65533:
        raise ValueError("Начальный порт должен быть в диапазоне 1024–65533.")
    for number in range(port, port + 3):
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
        "LAB4_PROMETHEUS_PORT": str(port + 1), "LAB4_GRAFANA_PORT": str(port + 2),
        "LAB4_DOCKER_ROOT": info["DockerRootDir"],
        "LAB4_RESULTS_DIR": str(out / "results"),
        "LAB4_UID": str(os.getuid()), "LAB4_GID": str(os.getgid()),
    }
    for service in IMAGES:
        env[f"LAB4_{service.upper()}_IMAGE"] = lock["images"][service]["ref"]
    for group in ("app", "db", "k6", "monitor"):
        env[f"LAB4_{group.upper()}_CPUS"] = ",".join(map(str, cpu[group]))
    # Compose env-file single quotes preserve paths containing spaces, '$' and '#'.
    if any("'" in value or "\n" in value for value in env.values()):
        raise ValueError("Пути не должны содержать одинарную кавычку или перенос строки.")
    (out / "stand.env").write_text("".join(f"{key}='{value}'\n" for key, value in env.items()))
    save(out / "stand.json", {
        "run": run, "project": f"mypills-lab4-{run}", "env": env,
        "created_utc": datetime.now(timezone.utc).isoformat(),
        "commit": command("git", "rev-parse", "HEAD", capture=True),
        "images": lock["images"], "source_hashes": lock["source_hashes"],
        "config_hashes": hashes([COMPOSE, Path(__file__), ROOT / "lab4/monitoring", ROOT / "tests/fixtures/e2e_seed.sql"]),
        "cpu": cpu, "available_memory_bytes": available,
        "docker": {key: info[key] for key in ("ServerVersion", "CgroupVersion", "Driver", "NCPU", "MemTotal", "DockerRootDir")},
    })
    print(f"RUN={run}\nAPI=http://127.0.0.1:{port}\nPrometheus=http://127.0.0.1:{port+1}\nGrafana=http://127.0.0.1:{port+2}")


def compose(run, *args, capture=False):
    out = directory(run)
    state = json.loads((out / "stand.json").read_text())
    # Keep ambient LAB4_* and COMPOSE_* variables from overriding the frozen env-file.
    env = {key: value for key, value in os.environ.items()
           if not key.startswith(("LAB4_", "COMPOSE_"))}
    result = subprocess.run([
        "docker", "compose", "--env-file", str(out / "stand.env"),
        "-p", state["project"], "-f", str(COMPOSE), *args,
    ], cwd=ROOT, env=env, check=True, text=True,
        stdout=subprocess.PIPE if capture else None)
    return result.stdout.strip() if capture else None


def validate_inputs(state):
    for key in ("source_hashes", "config_hashes"):
        if hashes([ROOT / name for name in state[key]]) != state[key]:
            raise ValueError("Входные файлы изменены после init; создайте новое окружение.")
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
            checks["targets"] = len(query(state, 'up{job=~"mypills-api|cadvisor|prometheus"} == 1')) == 3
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
    actual = []
    checks["container_count"] = len(containers) == 5
    for container in containers:
        service = container["Config"]["Labels"]["com.docker.compose.service"]
        host = container["HostConfig"]
        group = service if service in ("app", "db") else "monitor"
        checks[f"{service}:cpuset"] = host["CpusetCpus"] == state["env"][f"LAB4_{group.upper()}_CPUS"]
        checks[f"{service}:restart"] = host["RestartPolicy"]["Name"] == "no"
        checks[f"{service}:alive"] = container["State"]["Running"] and not container["State"]["OOMKilled"]
        checks[f"{service}:image"] = container["Image"] == state["images"][service]["id"]
        memory_mib = {"app": 512, "db": 768, "prometheus": 640, "grafana": 512, "cadvisor": 384}[service]
        checks[f"{service}:memory_limit"] = host["Memory"] == memory_mib * 1024**2 and host["MemorySwap"] == host["Memory"]
        quota = {"app": 1, "db": 1, "prometheus": 0.75, "grafana": 0.5, "cadvisor": 0.5}[service]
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


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("check", "build", "init", "up", "verify", "down"))
    parser.add_argument("--run")
    parser.add_argument("--port", type=int, default=18440, help="API port; Prometheus +1, Grafana +2")
    args = parser.parse_args()
    if args.action == "check":
        info, cpu, available = preflight()
        print(json.dumps({"cpu": cpu, "available_memory_bytes": available,
                          "docker_version": info["ServerVersion"]}, indent=2))
    elif args.action == "build":
        build()
    elif args.action == "init":
        initialize(args.run or datetime.now(timezone.utc).strftime("%Y%m%dt%H%M%Sz"), args.port)
    elif args.action == "up":
        out = directory(args.run)
        state = json.loads((out / "stand.json").read_text())
        preflight()
        validate_inputs(state)
        if (out / "started.json").exists():
            raise ValueError("Это окружение уже запускалось; создайте новый run. Для проверки используйте verify.")
        compose(args.run, "--profile", "load", "config", "--quiet")
        (out / "compose.yaml").write_text(compose(args.run, "--profile", "load", "config", capture=True) + "\n")
        save(out / "started.json", {"started_utc": datetime.now(timezone.utc).isoformat()})
        try:
            compose(args.run, "up", "-d", "--no-build", "--pull", "never", "--wait", "--wait-timeout", "120")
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
    elif args.action == "down":
        compose(args.run, "--profile", "load", "down", "--volumes")


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, subprocess.CalledProcessError) as error:
        print(f"Ошибка: {error}", file=sys.stderr)
        sys.exit(1)

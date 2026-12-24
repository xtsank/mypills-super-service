import fcntl
import gzip
import json
import os
from pathlib import Path
import re
import runpy
import shutil
import signal
import subprocess
import sys
import platform
import tarfile
import time
from datetime import datetime, timezone
from urllib.parse import urlencode
from urllib.request import Request, urlopen
from uuid import uuid4

from .profiles import plan

ROOT = Path(__file__).resolve().parents[2]
PYTHON = ROOT / ".tools/lab4-analysis/bin/python"
STAND = ROOT / "scripts/lab4-stand.py"


def stand():
    return runpy.run_path(str(STAND))


def clean_text(text):
    text = re.sub(r'eyJ[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+', '<JWT redacted>', text)
    return re.sub(r'(?im)(password|secret_key|authorization)(["\s:=]+)([^\s,}\n]+)',
                  r'\1\2<redacted>', text)


def build():
    s = stand()
    s["build"]()
    if not PYTHON.exists():
        s["command"](sys.executable, "-m", "venv", str(PYTHON.parent.parent))
    s["command"](str(PYTHON), "-m", "pip", "install", "--only-binary=:all:",
                 "-r", "lab4/analysis-requirements.txt")
    (PYTHON.parent.parent / "freeze.txt").write_text(s["command"](str(PYTHON), "-m", "pip", "freeze", capture=True) + "\n")


def check():
    s = stand()
    info, cpu, available = s["preflight"]()
    lock = json.loads(s["LOCK"].read_text())
    if lock["source_hashes"] != s["source_hashes"]():
        raise ValueError("Исходники изменились; сначала make lab4-build.")
    if not PYTHON.exists():
        raise ValueError("Нет окружения графиков; сначала make lab4-build.")
    s["command"](str(PYTHON), "-c", "import matplotlib,numpy; print('plots:',matplotlib.__version__,numpy.__version__)")
    installed = s["command"](str(PYTHON), "-m", "pip", "freeze", capture=True).splitlines()
    expected = (ROOT / "lab4/analysis-requirements.txt").read_text().splitlines()
    if sorted(installed) != sorted(expected):
        raise ValueError("Зависимости анализа отличаются от зафиксированных; пересоздайте .tools/lab4-analysis через make lab4-build.")
    if shutil.disk_usage(ROOT).free < 2 * 1024**3:
        raise ValueError("Для одного прогона нужно не менее 2 ГиБ свободного диска.")
    print(f"Docker {info['ServerVersion']}; свободная RAM {available // 1024**2} МиБ; CPU {cpu['physical_cores']}")
    return s


def api(url, data=None):
    request = Request(url, data=data, method="POST" if data is not None else "GET")
    with urlopen(request, timeout=20) as response:
        result = json.load(response)
    if result.get("status") != "success":
        raise ValueError(f"Prometheus: {result.get('error', 'unsuccessful response')}")
    return result["data"]


def containers(s, state):
    ids = s["command"]("docker", "ps", "-aq", "--filter",
                       f"label=com.docker.compose.project={state['project']}", capture=True).split()
    if not ids:
        return []
    inspected = json.loads(s["command"]("docker", "inspect", *ids, capture=True))
    return [{"service": c["Config"]["Labels"]["com.docker.compose.service"],
             "id": c["Id"], "image": c["Image"], "state": c["State"], "restarts": c["RestartCount"],
             "cpu_set": c["HostConfig"]["CpusetCpus"], "cpu_quota": c["HostConfig"]["NanoCpus"],
             "memory_limit": c["HostConfig"]["Memory"]} for c in inspected]


def archive(out):
    temporary = out.parent / (out.name + ".tar.gz.part")
    with tarfile.open(temporary, "w:gz") as tar:
        for child in sorted(out.iterdir()):
            if child.name != "artifacts.tar.gz":
                tar.add(child, arcname=out.name + "/" + child.name)
    temporary.replace(out / "artifacts.tar.gz")


def export(s, state, out, begin, end, rate_window=10):
    base = f"http://127.0.0.1:{state['env']['LAB4_PROMETHEUS_PORT']}/api/v1/"
    rid = f'run_id="{state["run"]}"'
    service = "container_label_com_docker_compose_service"
    resource = rid + f',container_label_com_docker_compose_project="{state["project"]}",name!~"{state["project"]}-k6-run-.*"'
    queries = {
        "raw_resources": '{__name__=~"container_cpu_usage_seconds_total|container_memory_working_set_bytes|container_fs_reads_bytes_total|container_fs_writes_bytes_total|container_network_receive_bytes_total|container_network_transmit_bytes_total|container_oom_events_total|container_last_seen",' + resource + '}',
        "cpu_percent": f'100 * sum by ({service}) (rate(container_cpu_usage_seconds_total{{{resource}}}[{rate_window}s]))',
        "ram_bytes": f'max by ({service}) (container_memory_working_set_bytes{{{resource}}})',
        "up": f'up{{{rid}}}',
        "sql_count": f'sum by (mode,outcome) (mypills_db_operations_total{{{rid}}})',
        "sql_sum": f'sum by (mode,outcome) (mypills_db_operation_duration_seconds_sum{{{rid}}})',
        "sql_buckets": f'sum by (mode,outcome,le) (mypills_db_operation_duration_seconds_bucket{{{rid}}})',
        "sql_raw": '{__name__=~"mypills_db_.*|go_sql_.*",' + rid + '}',
    }
    if "LAB6_LOG_LEVEL" in state["env"]:
        for key, metric in (("rss_bytes", "container_memory_rss"), ("cache_bytes", "container_memory_cache")):
            queries[key] = f'max by ({service}) ({metric}{{{resource}}})'
    for name, metric in [("disk_read_bps", "container_fs_reads_bytes_total"), ("disk_write_bps", "container_fs_writes_bytes_total"),
                         ("network_rx_bps", "container_network_receive_bytes_total"), ("network_tx_bps", "container_network_transmit_bytes_total")]:
        queries[name] = f'sum by ({service}) (rate({metric}{{{resource}}}[{rate_window}s]))'
    collected = {"start": begin, "end": end, "step_seconds": 2, "rate_window_seconds": rate_window,
                 "series": {}, "errors": {}}
    for name, query in queries.items():
        try:
            data = api(base + "query_range?" + urlencode({"query": query, "start": begin - 10, "end": end, "step": 2}))
            collected["series"][name] = data["result"]
        except Exception as error:
            collected["errors"][name] = clean_text(str(error))
    with gzip.open(out / "prometheus.json.gz", "wt") as file:
        json.dump(collected, file, allow_nan=False)
    snapshot = api(base + "admin/tsdb/snapshot?skip_head=false", b"")["name"]
    pid = s["compose"](state["run"], "ps", "-q", "prometheus", capture=True)
    s["command"]("docker", "cp", f"{pid}:/prometheus/snapshots/{snapshot}", str(out / "prometheus-tsdb"))
    if collected["errors"]:
        raise ValueError("Часть метрик не экспортирована; тома сохранены для восстановления.")


def start_and_prepare(s, state, users, fixture_day):
    run_id = state["run"]
    s["command"](sys.executable, str(STAND), "up", "--run", run_id)
    monitoring = runpy.run_path(str(ROOT / "scripts/monitoring.py"))
    url = monitoring["connect_lab4_live"](state["project"], run_id)
    print(f"\nRUN={run_id}\nОбщая Grafana: {url}\n"
          f"Подготовка {users} аккаунтов. CPU и память уже видны; "
          "графики k6 появятся после подготовки. Обновите открытую страницу Grafana (F5).", flush=True)
    s["prepare_users"](run_id, users, fixture_day)
    return url


def run(args):
    s = stand()
    normal, stress = args.normal, args.stress
    levels = None
    if args.profile not in ("ramp", "ramp-linear") and not args.validation and normal is None:
        if not (s["RUNS"] / "levels.json").exists():
            raise ValueError("Сначала два сопоставимых ramp и make lab4-report; уровни нагрузки ещё не назначены.")
        levels = json.loads((s["RUNS"] / "levels.json").read_text())
        normal, stress = levels["normal"], stress or levels["stress"]
    schedule = plan(args.profile, args.repeat, normal, stress, args.steps, args.validation,
                    args.start_vus, args.end_vus, args.duration,
                    args.measure_seconds, args.warmup_seconds, args.grace_seconds)
    lock_path = ROOT / ".tools/lab4/run.lock"
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    with lock_path.open("w") as mutex:
        try:
            fcntl.flock(mutex, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as error:
            raise ValueError("Другой прогон ЛР №4 ещё выполняется.") from error
        check()
        running = [json.loads(line) for line in s["command"]("docker", "ps", "--format", "json", capture=True).splitlines()]
        if any("mypills-lab4-" in c.get("Names", "") for c in running):
            raise ValueError("Сначала остановите другой работающий стенд ЛР №4.")
        run_id = args.run or (("check-" if args.validation else "") + args.profile + f"-r{args.repeat}-" +
                               datetime.now(timezone.utc).strftime("%Y%m%dt%H%M%Sz-") + uuid4().hex[:6])
        if getattr(args, "lab6", False) and not run_id.startswith("lab6-"):
            run_id = "lab6-" + run_id
        s["initialize"](run_id, args.port, args.k6_memory_mib)
        out = s["directory"](run_id)
        state = json.loads((out / "stand.json").read_text())
        prepared = json.loads(s["LOCK"].read_text())
        fixture_day = prepared.get("fixture_date", state["created_utc"][:10])
        meta = {"version": 1, "run": run_id, "profile": args.profile, "repeat": args.repeat,
                "validation_only": args.validation, "status": "preparing", "fixture_date": fixture_day,
                "monitoring_mode": "shared",
                "experiment": "lab6" if getattr(args, "lab6", False) else "lab4",
                "series": getattr(args, "series", None),
                "batch": getattr(args, "batch", None), "cycle": getattr(args, "cycle", None),
                "tracing": getattr(args, "tracing", "off"), "log_level": getattr(args, "log_level", "info"),
                "plan": schedule, "created_utc": state["created_utc"], "errors": [],
                "comparison": {"images": {k:v["id"] for k,v in state["images"].items()},
                    "source": state["source_hashes"], "config": state["config_hashes"], "cpu": state["cpu"],
                    "host": {"kernel": platform.release(), "machine": platform.machine(), "docker": state["docker"]["ServerVersion"]},
                    "fixture_date": fixture_day, "plan": schedule}}
        if levels is not None:
            from .report import fingerprint
            if fingerprint(meta["comparison"], False) != levels["base_fingerprint"]:
                raise ValueError("Окружение изменилось после ramp. Повторите ramp в текущих условиях.")
            meta["ramp_runs"] = levels["ramp_runs"]
        meta["host_before"] = {"loadavg": Path("/proc/loadavg").read_text().strip(),
                               "meminfo": Path("/proc/meminfo").read_text()}
        s["save"](out / "run.json", meta)
        s["save"](out / "results/load-plan.json", schedule)
        # Preserve actual dirty-tree inputs as well as hashes and commit IDs.
        for name in sorted(set(state["source_hashes"]) | set(state["config_hashes"])):
            destination = out / "inputs" / name
            destination.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(ROOT / name, destination)
        freeze = s["command"](str(PYTHON), "-m", "pip", "freeze", capture=True)
        (out / "analysis-dependencies.txt").write_text(freeze + "\n")
        process = None
        load_name = state["project"] + "-load"
        begin = None
        export_ok = False
        status = 0

        def interrupted(_signum, _frame):
            raise KeyboardInterrupt

        previous = {sig: signal.signal(sig, interrupted) for sig in (signal.SIGINT, signal.SIGTERM)}
        try:
            shared_grafana = start_and_prepare(s, state, schedule["max_vus"], fixture_day)
            s["validate_inputs"](state)
            meta["status"] = "running"
            s["save"](out / "run.json", meta)
            env = {k:v for k,v in os.environ.items() if not k.startswith(("LAB4_", "COMPOSE_"))}
            cmd = ["docker", "compose", "--env-file", str(out / "stand.env"), "-p", state["project"],
                   "-f", str(s["COMPOSE"]), "run", "--pull", "never", "--name", load_name, "--no-deps", "-T",
                   "-e", f"LAB4_ERROR_PERCENT={schedule['error_percent']}",
                   "-e", f"LAB4_PAUSE_SCALE={schedule['pause_scale']}", "k6", "run", "--quiet",
                   "--tag", f"run_id={run_id}", "--tag", f"test_id={run_id}",
                   "--out", "experimental-prometheus-rw", "--out", "json=/results/samples.jsonl", "/scripts/load.js"]
            print(f"\nНачало нагрузки. Результаты: {out}\nGrafana: {shared_grafana}", flush=True)
            with (out / "k6.log").open("w") as log, (out / "k6.log").open() as tail:
                process = subprocess.Popen(cmd, cwd=ROOT, env=env, stdout=log, stderr=subprocess.STDOUT)
                marked = set()
                while True:
                    for line in tail.readlines():
                        match = re.search(r"LAB4_ORIGIN=(\d+(?:\.\d+)?)", line)
                        if match and begin is None:
                            begin = float(match[1])
                            meta["origin"] = begin
                            s["save"](out / "run.json", meta)
                    # k6 --quiet can suppress console.log. Its JSON output also
                    # contains the exact scenario start as a gauge sample.
                    samples = out / "results/samples.jsonl"
                    if begin is None and samples.exists():
                        with samples.open() as sample_file:
                            for line in sample_file:
                                try:
                                    point = json.loads(line)
                                except json.JSONDecodeError:
                                    continue  # the writer may still be completing a line
                                if point.get("type") == "Point" and point.get("metric") == "lab4_schedule_origin_seconds":
                                    begin = float(point["data"]["value"])
                                    meta["origin"] = begin
                                    s["save"](out / "run.json", meta)
                                    break
                    if begin is not None:
                        for phase in schedule["phases"]:
                            if phase["name"] not in marked and time.time() >= begin + phase["start"]:
                                try:
                                    s["annotate"](state, f"{phase['name']}: цель {phase['target']} VU", phase["name"], begin + phase["start"])
                                except Exception as error:
                                    meta["errors"].append("annotation: " + clean_text(str(error)))
                                marked.add(phase["name"])
                                print(f"Фаза {phase['name']}: цель {phase['target']} VU", flush=True)
                    if process.poll() is not None:
                        break
                    time.sleep(1)
            meta["k6_exit_code"] = process.returncode
            meta["status"] = "completed" if process.returncode == 0 else "failed"
            status = 0 if process.returncode == 0 else 1
            if begin is None:
                meta["status"] = "failed"
                meta["errors"].append("Не найдено время начала нагрузки k6")
                status = 1
            s["validate_inputs"](state)
        except KeyboardInterrupt:
            meta["status"] = "interrupted"
            status = 130
            print("Прерывание: останавливаю k6 и сохраняю данные.", flush=True)
        except Exception as error:
            meta["status"] = "failed"
            meta["errors"].append(clean_text(str(error)))
            status = 1
        finally:
            for sig in previous:
                signal.signal(sig, signal.SIG_IGN)
            try:
                # Ctrl+C can arrive during account preparation, before the load container exists.
                ids = s["command"]("docker", "ps", "-q", "--filter",
                                   f"label=com.docker.compose.project={state['project']}",
                                   "--filter", "label=com.docker.compose.service=k6", capture=True)
                if ids:
                    s["command"]("docker", "stop", "-t", "10", *ids.split())
                if process:
                    process.wait(timeout=15)
                    meta["k6_exit_code"] = process.returncode
                end = time.time()
                meta["ended"] = end
                meta["host_after"] = {"loadavg": Path("/proc/loadavg").read_text().strip(),
                                      "meminfo": Path("/proc/meminfo").read_text()}
                meta["origin"] = begin
                meta["containers"] = containers(s, state)
                (out / "services.log").write_text(clean_text(s["compose"](run_id, "logs", "--no-color", capture=True)) + "\n")
                try:
                    app_log = s["compose"](run_id, "exec", "-T", "app", "cat", "/tmp/mypills-lab4.log", capture=True)
                except subprocess.CalledProcessError:
                    # docker cp also works for a stopped/OOM-killed API container.
                    app_id = next((c["id"] for c in meta["containers"] if c["service"] == "app"), None)
                    if app_id:
                        s["command"]("docker", "cp", f"{app_id}:/tmp/mypills-lab4.log", str(out / "app.log"))
                    app_log = (out / "app.log").read_text() if (out / "app.log").exists() else ""
                (out / "app.log").write_text(clean_text(app_log))
                if (out / "k6.log").exists():
                    (out / "k6.log").write_text(clean_text((out / "k6.log").read_text()))
                # Allow the batch exporter to send its final spans before the
                # app is stopped. This delay is outside the measurement window.
                time.sleep(6 if getattr(args, "lab6", False) else 3)
                export(s, state, out, begin or end - 10, end,
                       rate_window=4 if args.profile == "lab6-remaining" else 10)
                export_ok = True
            except Exception as error:
                meta["errors"].append("export: " + clean_text(str(error)))
                status = status or 1
            try:
                if export_ok:
                    load_ids = [c["id"] for c in meta.get("containers", []) if c["service"] == "k6"]
                    if load_ids:
                        s["command"]("docker", "rm", *load_ids)
                    s["compose"](run_id, "--profile", "load", "down", "--volumes", "--remove-orphans")
                else:
                    s["compose"](run_id, "--profile", "load", "stop")
                meta["volumes_removed"] = export_ok
            except Exception as error:
                meta["errors"].append("cleanup: " + clean_text(str(error)))
                status = status or 1
            s["save"](out / "run.json", meta)
            try:
                s["command"](str(PYTHON), str(ROOT / "scripts/lab4-run.py"), "analyze", "--run", run_id, *(["--lab6"] if getattr(args, "lab6", False) else []))
            except Exception as error:
                meta["errors"].append("analysis: " + clean_text(str(error)))
                status = status or 1
            s["save"](out / "run.json", meta)
            if meta["errors"] and (out / "summary.json").exists():
                summary = json.loads((out / "summary.json").read_text())
                summary["eligible_for_capacity"] = False
                summary["quality"]["issues"].append({"code": "pipeline_errors", "details": meta["errors"]})
                s["save"](out / "summary.json", summary)
                with (out / "summary.md").open("a") as report:
                    report.write("\nОшибки конвейера: см. run.json. Прогон исключён из назначения нагрузки.\n")
            try:
                archive(out)
            finally:
                for sig, handler in previous.items():
                    signal.signal(sig, handler)
            print(f"\nСтатус: {meta['status']}; артефакты: {out}/artifacts.tar.gz", flush=True)
        return status

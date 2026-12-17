#!/usr/bin/env python3
"""Open all MyPills dashboards in one Grafana and connect existing data sources."""

import argparse
import copy
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import subprocess
import shutil
import sys
from urllib.request import urlopen

ROOT = Path(__file__).resolve().parents[1]
COMPOSE = ROOT / "docker-compose.monitoring.yaml"
NETWORK = "mypills-monitoring"
GENERATED = ROOT / ".tools/monitoring"
LABEL = "com.docker.compose."
SOURCES = {
    "lab3": ("docker-compose.lab3-report.yaml", {"results-db": "lab3-results-db"}),
    "lab4": ("docker-compose.lab4.yaml", {"prometheus": "lab4-prometheus"}),
    "lab5": ("docker-compose.lab5.yaml", {"prometheus": "lab5-prometheus", "loki": "lab5-loki",
                                         "lab5-history": "lab5-archive-prometheus"}),
}


def docker(*args):
    return subprocess.check_output(["docker", *args], cwd=ROOT, text=True).strip()


def containers():
    ids = docker("ps", "-q", "--filter", f"label={LABEL}project.working_dir={ROOT}").split()
    if not ids:
        return []
    # Inspect only metadata; do not read application credentials from container env.
    template = ('{"id":{{json .Id}},"name":{{json .Name}},'
                '"labels":{{json .Config.Labels}},"networks":{{json .NetworkSettings.Networks}}}')
    return [json.loads(line) for line in docker("inspect", "--format", template, *ids).splitlines()]


def select_sources(items, projects):
    selected = {}
    for lab, (filename, services) in SOURCES.items():
        candidates = [item for item in items
                      if filename in {Path(p).name for p in
                                      item["labels"].get(LABEL + "project.config_files", "").split(",")}
                      and item["labels"].get(LABEL + "service") in services
                      and item["labels"].get(LABEL + "oneoff", "false").lower() != "true"]
        project = projects.get(lab)
        if project:
            candidates = [item for item in candidates if item["labels"].get(LABEL + "project") == project]
            if not candidates:
                raise ValueError(f"{lab}: нет запущенных источников проекта {project}.")
        names = {item["labels"][LABEL + "project"] for item in candidates}
        if len(names) > 1:
            raise ValueError(f"{lab}: найдено несколько стендов: {', '.join(sorted(names))}. "
                             f"Выберите --{lab}-project или {lab.upper()}_PROJECT в make.")
        for item in candidates:
            alias = services[item["labels"][LABEL + "service"]]
            if alias in selected:
                raise ValueError(f"Несколько контейнеров для {alias}; нужен один источник на стенд.")
            selected[alias] = item
    return selected


def network_members():
    return json.loads(docker("network", "inspect", NETWORK, "--format", "{{json .Containers}}")) or {}


def archive_runs(root):
    runs = []
    for path in sorted(root.glob("*/prometheus-tsdb")):
        blocks = [json.loads(p.read_text()) for p in sorted(path.glob("*/meta.json"))]
        if not blocks:
            continue
        meta = path.parent / "run.json"
        run = json.loads(meta.read_text()) if meta.exists() else {}
        runs.append({**run, "run": path.parent.name, "path": path, "blocks": blocks,
                     "from": min(b["minTime"] for b in blocks),
                     "to": max(b["maxTime"] for b in blocks),
                     "completed": run.get("status") == "completed" and not run.get("validation_only", False)})
    return sorted(runs, key=lambda run: run["to"], reverse=True)


def prepare_archive(runs, destination):
    destination.mkdir(parents=True, exist_ok=True)
    ledger = destination.parent / "imported-blocks.json"
    imported = set(json.loads(ledger.read_text())) if ledger.exists() else set()
    added = 0
    for run in runs:
        for block in run["blocks"]:
            uid = block["ulid"]
            if uid in imported:
                continue
            target = destination / uid
            if not target.exists():
                temporary = destination / (uid + ".importing")
                shutil.copytree(run["path"] / uid, temporary, dirs_exist_ok=True)
                temporary.rename(target)
            imported.add(uid)
            added += 1
    ledger.write_text(json.dumps(sorted(imported)) + "\n")
    print(f"Архив ЛР №4: {len(runs)} прогонов, новых блоков: {added}.")
    return added


def archive_uid(run):
    return "lab4-run-" + hashlib.sha256(run["run"].encode()).hexdigest()[:16]


def phase_events(run):
    """Recover scheduled boundaries from the actual k6 origin, never after a stopped run."""
    origin = run.get("origin")
    plan = run.get("plan", {})
    if origin is None or not plan.get("phases"):
        return []
    scheduled_end = origin + plan["duration_seconds"]
    ended = run.get("ended", scheduled_end)
    events = []
    for phase in plan["phases"]:
        timestamp = origin + phase["start"]
        if timestamp >= ended:
            break
        kind, target = phase["kind"], phase["target"]
        if phase["name"] == "warmup":
            text = f"Начало испытания · прогрев · {target} VU"
        elif kind == "transition":
            text = f"{'Снижение' if target < phase['from_vus'] else 'Рост'}: {phase['from_vus']} → {target} VU"
        elif phase["name"].startswith("step_"):
            text = f"Ступень {target} VU"
        else:
            label = {"baseline": "Обычная нагрузка", "overload": "Перегрузка",
                     "recovery": "Восстановление", "measure": "Измерение"}.get(phase["name"], phase["name"])
            text = f"{label} · {target} VU"
            if phase["name"] == "measure":
                text += f" · ошибочные действия: {plan.get('error_percent', 0)}%"
        events.append({"time": round(timestamp * 1000), "text": text,
                       "tags": f"run:{run['run']},phase:{phase['name']}"})
    interrupted = run.get("status") == "interrupted" or ended < scheduled_end
    events.append({"time": round(min(ended, scheduled_end) * 1000),
                   "text": "Прогон прерван" if interrupted else "Завершение нагрузки",
                   "tags": f"run:{run['run']},phase:end"})
    if ended > scheduled_end:
        events.append({"time": round(ended * 1000), "text": "Завершение оставшихся сессий",
                       "tags": f"run:{run['run']},phase:drain"})
    return events


def archive_annotations(run):
    events = phase_events(run)
    if not events:
        return {"list": []}
    def literal(text):
        return "'" + text.replace("'", "''") + "'"
    rows = ",\n".join(f"({e['time']}, {literal(e['text'])}, {literal(e['tags'])})" for e in events)
    # VALUES needs no tables or writes: the existing read-only PostgreSQL source executes it.
    sql = ("WITH phase_times AS (\nSELECT to_timestamp(time_ms / 1000.0) AS time, text, tags\n"
           f"FROM (VALUES\n{rows}\n) AS phases(time_ms, text, tags)\n)\n"
           "SELECT time, text, tags FROM phase_times\nWHERE $__timeFilter(time)\nORDER BY time")
    return {"list": [{
        "name": "Фазы испытания", "enable": True, "hide": False,
        "iconColor": "rgba(0, 211, 255, 1)",
        "datasource": {"type": "grafana-postgresql-datasource", "uid": "lab3-postgres"},
        "target": {"refId": "Anno", "rawSql": sql, "format": "table", "editorMode": "code"},
    }]}


def live_annotations(run):
    """Use the k6 origin metric for phase markers without Grafana write credentials."""
    path = ROOT / "benchmark-results/lab4" / run / "run.json"
    if not path.exists():
        return {"list": []}
    plan = json.loads(path.read_text()).get("plan", {})
    meta = {"run": run, "origin": 0, "plan": plan}
    annotations = []
    for event in phase_events(meta):
        annotations.append({
            "name": event["text"], "enable": True, "hide": False,
            "iconColor": "rgba(0, 211, 255, 1)",
            "datasource": {"type": "prometheus", "uid": "${lab4_source}"},
            "expr": '(max(k6_lab4_schedule_origin_seconds{run_id="$run_id"}) + '
                    + str(event["time"] / 1000) + ') * 1000',
            "useValueForTime": True, "titleFormat": event["text"],
            "textFormat": event["text"], "step": "2s",
        })
    return {"list": annotations}


def archive_view(template, run):
    dashboard = copy.deepcopy(template)
    dashboard["uid"] = archive_uid(run)
    dashboard["title"] = "ЛР №4 · " + run["run"]
    dashboard["tags"] = ["mypills", "lab4-archive-run"]
    dashboard["time"] = {
        key: datetime.fromtimestamp(run[key] / 1000, timezone.utc).isoformat()
        for key in ("from", "to")
    }
    dashboard["refresh"] = ""
    dashboard["description"] = ("Сохранённый прогон " + run["run"] + ". "
                                "Маркеры фаз восстановлены по сохранённому расписанию и фактическому началу k6.")
    for variable in dashboard["templating"]["list"]:
        if variable["name"] in ("run_id", "lab4_source"):
            name = variable["name"]
            value = run["run"] if name == "run_id" else "lab4-archive-prometheus"
            variable.clear()
            variable.update(name=name, type="constant",
                            hide=2, skipUrlSync=True, query=value, current={"text": value, "value": value})
    dashboard["annotations"] = archive_annotations(run)
    return dashboard


def prepare_dashboards(runs, live_run=None):
    runs = [run for run in runs if not run["run"].startswith("check-")]
    out = GENERATED / "dashboards"
    out.mkdir(parents=True, exist_ok=True)
    def write_dashboard(path, value):
        # Provisioning must never see a partially written JSON during its periodic scan.
        temporary = path.with_suffix(".json.tmp")
        temporary.write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n")
        temporary.replace(path)
    dashboard = json.loads((ROOT / "lab4/monitoring/grafana/lab4.json").read_text())
    # Keep the original stand dashboard and its generator unchanged.
    def replace_datasource(value):
        if isinstance(value, dict):
            return {key: "${lab4_source}" if key == "uid" and item == "lab4-prometheus"
                    else replace_datasource(item) for key, item in value.items()}
        if isinstance(value, list):
            return [replace_datasource(item) for item in value]
        return value
    dashboard = replace_datasource(dashboard)
    dashboard["templating"]["list"].insert(0, {
        "name": "lab4_source", "label": "Источник", "type": "datasource", "query": "prometheus",
        "regex": "/^Lab4 /", "refresh": 1,
        "current": {"text": "Lab4 Archive Prometheus", "value": "lab4-archive-prometheus"},
        "options": [],
    })
    dashboard["links"] = [
        {"title": "Все прогоны ЛР №4", "type": "dashboards", "tags": ["lab4-archive-run"],
         "asDropdown": True, "keepTime": False, "includeVars": False, "targetBlank": False},
        {"title": "История и результаты", "type": "link", "url": "/d/mypills-home",
         "keepTime": False, "includeVars": False, "targetBlank": False},
        {"title": "Текущий стенд", "type": "link", "url": "/d/mypills-lab4-live",
         "keepTime": False, "includeVars": False, "targetBlank": False},
    ]
    archive_dir = out / "runs"
    archive_dir.mkdir(exist_ok=True)
    expected = set()
    for run in runs:
        view = archive_view(dashboard, run)
        path = archive_dir / (view["uid"] + ".json")
        expected.add(path.name)
        write_dashboard(path, view)
    for path in archive_dir.glob("lab4-run-*.json"):
        if path.name not in expected:
            path.unlink()
    live = copy.deepcopy(dashboard)
    live.update(uid="mypills-lab4-live", title="ЛР №4 · Текущий стенд", time={"from": "now-15m", "to": "now"})
    live["templating"]["list"][0] = {
        "name": "lab4_source", "type": "constant", "hide": 2, "skipUrlSync": True,
        "query": "lab4-prometheus", "current": {"text": "Lab4 Prometheus", "value": "lab4-prometheus"},
    }
    if live_run:
        variable = next(v for v in live["templating"]["list"] if v["name"] == "run_id")
        variable.clear()
        variable.update(name="run_id", label="Прогон", type="custom", skipUrlSync=True,
                        query=live_run, current={"text": live_run, "value": live_run},
                        multi=False, includeAll=False,
                        options=[{"text": live_run, "value": live_run, "selected": True}])
        live["annotations"] = live_annotations(live_run)
    else:
        # A stopped run still has data in the shared receiver. Pick its latest timestamp.
        variable = next(v for v in live["templating"]["list"] if v["name"] == "run_id")
        variable.update(query={"query": 'query_result(topk(1, max by (run_id) '
                                       '(last_over_time(container_last_seen{container_label_com_docker_compose_service="app"}[30d]))))',
                               "refId": "latest-run"}, regex='/run_id="([^"]+)"/', refresh=2)
    write_dashboard(out / "lab4-live.json", live)
    latest = next((run for run in runs if run["completed"]), runs[0] if runs else None)
    if latest:
        dashboard = archive_view(dashboard, latest)
        dashboard.update(uid="mypills-lab4", title="MyPills · ЛР №4 · Нагрузочное тестирование", tags=["mypills", "lab4"])
    home = json.loads((ROOT / "grafana/shared/home.json").read_text())
    lines = ["Сохранённые прогоны ЛР №4. Ссылка выбирает прогон и его точный диапазон времени.", "",
             "| Прогон | Дата (UTC) |", "| --- | --- |"]
    for run in runs:
        url = f"/d/{archive_uid(run)}?from={run['from']}&to={run['to']}"
        date = datetime.fromtimestamp(run["from"] / 1000, timezone.utc).strftime("%Y-%m-%d %H:%M")
        lines.append(f"| [{run['run']}]({url}) | {date} |")
    home["panels"].append({"id": 2, "type": "text", "title": "История ЛР №4",
                            "gridPos": {"x": 0, "y": 12, "w": 24, "h": max(8, len(runs) + 4)},
                            "options": {"mode": "markdown", "content": "\n".join(lines)}})
    for name, value in (("home", home), ("lab4", dashboard)):
        write_dashboard(out / (name + ".json"), value)


def start_lab3_history():
    runs = [p.parent.name for p in sorted((ROOT / "benchmark-results").glob("*/summary.json"))
            if (p.parent / "samples.csv").is_file()]
    if not runs:
        return
    def report(*args, run="local"):
        env = dict(os.environ, LAB3_RUN_ID=run)
        return subprocess.check_output([
            "docker", "compose", "--env-file", "/dev/null", "-p", "mypills-lab3-report",
            "-f", str(ROOT / "docker-compose.lab3-report.yaml"), *args,
        ], cwd=ROOT, env=env, text=True).strip()
    report("up", "-d", "--wait", "--wait-timeout", "90", "results-db")
    existing = set(report("exec", "-T", "results-db", "psql", "-U", "lab3_results", "-d", "lab3_results",
                          "-Atc", "SELECT run_id FROM lab3_runs").splitlines())
    for run in runs:
        if run not in existing:
            report("run", "--rm", "--no-deps", "importer", run=run)
    print(f"История ЛР №3: {len(runs)} сохранённых прогонов.")


def connect_sources(selected, owned_ids):
    wanted = {item["id"] for item in selected.values()}
    # Only this dedicated network is managed here. Source stacks keep their own networks.
    for container_id in network_members():
        if container_id not in owned_ids and container_id not in wanted:
            docker("network", "disconnect", NETWORK, container_id)
    for alias, item in selected.items():
        current = item["networks"].get(NETWORK)
        if current and alias not in (current.get("Aliases") or []):
            docker("network", "disconnect", NETWORK, item["id"])
            current = None
        if not current:
            docker("network", "connect", "--alias", alias, NETWORK, item["id"])
        print(f"{alias}: {item['name'].lstrip('/')}")
    for _, aliases in SOURCES.values():
        for alias in aliases.values():
            if alias not in selected:
                print(f"{alias}: стенд не запущен; дашборд доступен без данных.")


def connect_lab4_live(project, run):
    """Attach a new Lab4 run to an already running shared Grafana before load."""
    items = containers()
    grafana = next((item for item in items
                    if item["labels"].get(LABEL + "project") == "mypills-monitoring"
                    and item["labels"].get(LABEL + "service") == "grafana"
                    and NETWORK in item["networks"]), None)
    if grafana is None:
        return None
    target = select_sources(items, {"lab4": project})["lab4-prometheus"]
    if NETWORK not in target["networks"]:
        raise ValueError("Prometheus стенда не подключён к сети общего мониторинга.")
    # The datasource always points to the persistent receiver, never the temporary stand.
    prepare_dashboards(archive_runs(ROOT / "benchmark-results/lab4"), live_run=run)
    published = docker("port", grafana["id"], "3000/tcp").splitlines()[0]
    port = int(published.rsplit(":", 1)[1])
    return f"http://127.0.0.1:{port}/d/mypills-lab4-live?from=now-15m&to=now&refresh=5s"


def grafana_port():
    grafana = next((item for item in containers()
                    if item["labels"].get(LABEL + "project") == "mypills-monitoring"
                    and item["labels"].get(LABEL + "service") == "grafana"), None)
    if grafana:
        return int(docker("port", grafana["id"], "3000/tcp").splitlines()[0].rsplit(":", 1)[1])
    return 3000


def ensure_lab4_monitoring(run, port=None):
    """Start the single Grafana and persistent receiver before preparing the stand."""
    port = port or grafana_port()
    prepare_dashboards(archive_runs(ROOT / "benchmark-results/lab4"), live_run=run)
    compose(port, "up", "-d", "--wait", "--wait-timeout", "120", "live-prometheus", "grafana")
    ensure_live_datasource(port)
    return f"http://127.0.0.1:{port}/d/mypills-lab4-live?from=now-15m&to=now&refresh=5s"


def ensure_live_datasource(port):
    # Mounted provisioning files are read at Grafana startup, not on every dashboard poll.
    with urlopen(f"http://127.0.0.1:{port}/api/datasources/uid/lab4-prometheus", timeout=5) as response:
        source = json.load(response)
    if source["url"] != "http://live-prometheus:9090":
        compose(port, "up", "-d", "--force-recreate", "--wait", "--wait-timeout", "120", "grafana")


def compose(port, *args):
    env = {key: value for key, value in os.environ.items() if not key.startswith("COMPOSE_")}
    env["MONITORING_PORT"] = str(port)
    env["MONITORING_UID"] = str(os.getuid())
    env["MONITORING_GID"] = str(os.getgid())
    result = subprocess.run([
        "docker", "compose", "--env-file", "/dev/null", "-p", "mypills-monitoring",
        "-f", str(COMPOSE), *args,
    ], cwd=ROOT, env=env, check=True, text=True, stdout=subprocess.PIPE)
    return result.stdout.strip()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("up", "down"))
    parser.add_argument("--port", type=int, default=3000)
    for lab in SOURCES:
        parser.add_argument(f"--{lab}-project", default="")
    args = parser.parse_args()
    if not 1024 <= args.port <= 65535:
        parser.error("--port должен быть в диапазоне 1024–65535")
    if args.action == "down":
        owned = set(compose(args.port, "ps", "-a", "-q").splitlines())
        networks = docker("network", "ls", "--format", "{{.Name}}").splitlines()
        if NETWORK in networks:
            for container_id in network_members():
                if container_id not in owned:
                    docker("network", "disconnect", NETWORK, container_id)
        compose(args.port, "down")
        return
    # Resolve ambiguities before changing any containers or network connections.
    projects = {lab: getattr(args, lab + "_project") for lab in SOURCES}
    selected = select_sources(containers(), projects)
    lab3 = selected.get("lab3-results-db")
    if not lab3 or lab3["labels"][LABEL + "project"] == "mypills-lab3-report":
        start_lab3_history()
        selected = select_sources(containers(), projects)
    runs = archive_runs(ROOT / "benchmark-results/lab4")
    added = prepare_archive(runs, GENERATED / "prometheus")
    lab4 = selected.get("lab4-prometheus")
    live_run = lab4["labels"][LABEL + "project"].removeprefix("mypills-lab4-") if lab4 else None
    prepare_dashboards(runs, live_run=live_run)
    if added:
        compose(args.port, "up", "-d", "--force-recreate", "archive-prometheus")
    compose(args.port, "up", "-d", "--wait", "--wait-timeout", "120")
    ensure_live_datasource(args.port)
    owned = set(compose(args.port, "ps", "-q").splitlines())
    connect_sources(selected, owned)
    print(f"Grafana: http://127.0.0.1:{args.port}/")
    print(f"Папка MyPills: http://127.0.0.1:{args.port}/dashboards/f/mypills")


if __name__ == "__main__":
    try:
        main()
    except (ValueError, subprocess.CalledProcessError) as error:
        print(error, file=sys.stderr)
        sys.exit(1)

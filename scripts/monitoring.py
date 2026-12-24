#!/usr/bin/env python3
"""Open all MyPills dashboards in one Grafana and connect existing data sources."""

import argparse
import copy
from datetime import datetime, timezone
import hashlib
import gzip
import json
import math
import os
from pathlib import Path
from zoneinfo import ZoneInfo
import subprocess
import shutil
import sys
from urllib.request import urlopen

ROOT = Path(__file__).resolve().parents[1]
COMPOSE = ROOT / "docker-compose.monitoring.yaml"
NETWORK = "mypills-monitoring"
GENERATED = ROOT / ".tools/monitoring"
LAB6_SELECTED_SERIES = "20261223t093632z-c80094"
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
                      if (filename in {Path(p).name for p in
                                      item["labels"].get(LABEL + "project.config_files", "").split(",")}
                          or (lab == "lab4" and "docker-compose.testing-lab6.yaml" in {Path(p).name for p in item["labels"].get(LABEL + "project.config_files", "").split(",")}))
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


def lab6_label(run):
    profiles = {"ramp": "Рост нагрузки", "ramp-linear": "Плавный рост нагрузки",
                "stress": "Перегрузка и восстановление", "steady": "Стабильная нагрузка",
                "steady-errors10": "Стабильная нагрузка, 10% ошибок",
                "steady-errors20": "Стабильная нагрузка, 20% ошибок"}
    trace = run.get("tracing") == "on"
    debug = run.get("log_level") == "debug"
    mode = ("с трассировкой и расширенным логированием" if trace and debug else
            "с трассировкой" if trace else "с расширенным логированием" if debug else
            "без трассировки, обычное логирование")
    prefix = "Пробный: " if not run.get("series") else ""
    stamp = run.get("origin") or run.get("from", 0) / 1000
    if not stamp and run.get("created_utc"):
        stamp = datetime.fromisoformat(run["created_utc"].replace("Z", "+00:00")).timestamp()
    date = datetime.fromtimestamp(stamp, ZoneInfo("Europe/Moscow")).strftime("%d.%m.%Y %H:%M:%S") if stamp else "дата неизвестна"
    warning = " · начало нагрузки не определено" if run.get("origin") is None else ""
    return f"{prefix}{profiles.get(run.get('profile'), run.get('profile', 'Прогон'))} · {mode} · {date}{warning}"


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


def lab6_repeat_groups(runs):
    """Return complete, matching cycles from the latest repeat batch."""
    cycles = {}
    for run in runs:
        if run.get("profile") == "lab6-remaining" or not run.get("batch") or not run.get("cycle") or run.get("status") != "completed" or run.get("origin") is None:
            continue
        mode = {("off", "info"): "base", ("on", "info"): "trace", ("off", "debug"): "debug"}.get(
            (run.get("tracing"), run.get("log_level")))
        if not mode:
            continue
        try:
            summary = json.loads((run["path"].parent / "summary.json").read_text())
        except (OSError, ValueError):
            continue
        if summary.get("quality", {}).get("issues") or summary.get("counts", {}).get("unexpected_error"):
            continue
        comparison = run.get("comparison", {})
        fingerprint = json.dumps({k: comparison.get(k) for k in
                                  ("images", "source", "config", "cpu", "host", "fixture_date", "plan")}, sort_keys=True)
        for phase in summary.get("phases", []):
            if phase.get("kind") in ("warmup", "transition", "drain"):
                continue
            key = (run["batch"], run["profile"], phase["name"], phase.get("target"), fingerprint)
            cycle = cycles.setdefault((key, run["cycle"]), {})
            # An ambiguous duplicate cannot contribute to an average.
            cycle[mode] = None if mode in cycle else (run, phase)
    groups = {}
    for (key, cycle), modes in cycles.items():
        if set(modes) == {"base", "trace", "debug"} and all(modes.values()):
            groups.setdefault(key, []).append((cycle, modes))
    if not groups:
        return []
    latest = max(groups, key=lambda key: max(r["to"] for _, modes in groups[key] for r, _ in modes.values()))[0]
    return [(key, sorted(values)) for key, values in groups.items() if key[0] == latest]


def lab6_repeat_values(cycles, service, metric):
    values = {}
    for mode in ("base", "trace", "debug"):
        samples = []
        for _, modes in cycles:
            value = modes[mode][1].get("resources", {}).get(service, {}).get(metric, {}).get("mean")
            if isinstance(value, (int, float)) and math.isfinite(value):
                samples.append(value)
        if len(samples) == len(cycles):
            values[mode] = samples
    return values


def lab6_repeat_table(groups, service):
    lines = ["Среднее арифметическое средних за фазу, каждый прогон имеет одинаковый вес. "
             "В скобках минимум и максимум средних прогонов. RAM — working set, CPU 100% = одно ядро.", "",
             "| Фаза | Режим | n | CPU % (мин–макс) | Δ CPU | RAM МиБ (мин–макс) | Δ RAM | Прогоны |",
             "|---|---|---:|---:|---:|---:|---:|---|"]
    names = {"base": "обычное логирование", "trace": "с трассировкой", "debug": "расширенное логирование"}
    for key, cycles in sorted(groups):
        cpu = lab6_repeat_values(cycles, service, "cpu_percent")
        ram = lab6_repeat_values(cycles, service, "ram_bytes")
        def display(samples, divisor=1):
            return f"{sum(samples)/len(samples)/divisor:.2f} ({min(samples)/divisor:.2f}–{max(samples)/divisor:.2f})"
        def delta(samples, baseline):
            base = sum(baseline) / len(baseline)
            return f"{(sum(samples)/len(samples)/base-1)*100:+.1f}%" if base else "—"
        for mode, name in names.items():
            if mode not in cpu or mode not in ram or "base" not in cpu or "base" not in ram:
                continue
            links = []
            for cycle, modes in cycles:
                run = modes[mode][0]
                uid = "testing-lab6-" + hashlib.sha256(run["run"].encode()).hexdigest()[:16]
                links.append(f"[{cycle}](/d/{uid}?from={run['from']}&to={run['to']})")
            lines.append(f"| {key[1]} / {key[2]} · {key[3]} VU | {name} | {len(cycles)} | "
                         f"{display(cpu[mode])} | {delta(cpu[mode], cpu['base'])} | "
                         f"{display(ram[mode], 1024**2)} | {delta(ram[mode], ram['base'])} | {', '.join(links)} |")
    return "\n".join(lines)


def lab6_full_series(runs):
    """Select the latest original suite, separately from short repeat batches."""
    suites = {}
    for run in runs:
        if run.get("series") and not run.get("batch") and run.get("origin") is not None:
            suites.setdefault(run["series"], []).append(run)
    required = {"ramp", "stress", "steady", "steady-errors10", "steady-errors20"}
    candidates = [items for items in suites.values() if required <= {r["profile"] for r in items}]
    return max(candidates, key=lambda items: max(r["to"] for r in items)) if candidates else []


def lab6_incomplete_ramp_phases(runs):
    # A stopped API leaves incomplete metric samples in the final ramp step.
    excluded = set()
    for run in runs:
        if run.get("profile") != "ramp":
            continue
        try:
            summary = json.loads((run["path"].parent / "summary.json").read_text())
        except (OSError, ValueError):
            continue
        if any(issue.get("code") == "stale_container_metrics" for issue in summary.get("quality", {}).get("issues", [])):
            phases = [p for p in summary.get("phases", []) if p.get("kind") == "measure"]
            if phases:
                excluded.add(phases[-1]["name"])
    return excluded


def lab6_comparison(runs, service="app", full_series=False):
    """Compare only matching phases from the same explicitly named series."""
    groups = lab6_repeat_groups(runs)
    if groups:
        return lab6_repeat_table(groups, service)
    excluded = lab6_incomplete_ramp_phases(runs) if full_series else set()
    rows = []
    for run in runs:
        if not run.get("series") or run.get("status") != "completed" or run.get("origin") is None:
            continue
        try:
            summary = json.loads((run["path"].parent / "summary.json").read_text())
        except (OSError, ValueError):
            continue
        issues = summary.get("quality", {}).get("issues", [])
        if issues and not (full_series and run.get("profile") == "ramp" and
                           all(i.get("code") == "stale_container_metrics" for i in issues)):
            continue
        for phase in summary.get("phases", []):
            if phase.get("kind") in ("warmup", "transition", "drain"):
                continue
            if full_series and run.get("profile") == "ramp" and phase["name"] in excluded:
                continue
            resources = phase.get("resources", {}).get(service, {})
            cpu = resources.get("cpu_percent", {}).get("mean")
            ram = resources.get("ram_bytes", {}).get("mean")
            if cpu is not None and ram is not None:
                rows.append((run, phase, cpu, ram / 1024**2))
    baselines = {}
    def key(run, phase):
        comparison = run.get("comparison", {})
        fingerprint = json.dumps({k: comparison.get(k) for k in ("images", "source", "config", "cpu", "host", "fixture_date")}, sort_keys=True)
        return (run["series"], run["profile"], phase["name"], phase.get("target"), fingerprint)
    for run, phase, cpu, ram in rows:
        if run.get("tracing") == "off" and run.get("log_level") == "info":
            baselines[key(run, phase)] = (cpu, ram)
    lines = ["Один прогон на режим: разброс результатов не оценён. CPU: 100% = одно логическое ядро; память — working set.", "",
             "| Серия | Профиль / фаза | Режим | CPU % | Δ CPU | RAM МиБ | Δ RAM | Прогон |",
             "|---|---|---|---:|---:|---:|---:|---|"]
    for run, phase, cpu, ram in rows:
        mode = "с трассировкой" if run.get("tracing") == "on" else ("расширенное логирование" if run.get("log_level") == "debug" else "обычное логирование")
        base = baselines.get(key(run, phase))
        def delta(value, base_value):
            return f"{(value / base_value - 1) * 100:+.1f}%" if base_value else "—"
        uid = "testing-lab6-" + hashlib.sha256(run["run"].encode()).hexdigest()[:16]
        dcpu, dram = (delta(cpu, base[0]), delta(ram, base[1])) if base else ("—", "—")
        lines.append(f"| {run['series']} | {run['profile']} / {phase['name']} | {mode} | {cpu:.2f} | {dcpu} | {ram:.2f} | {dram} | [{lab6_label(run)}](/d/{uid}?from={run['from']}&to={run['to']}) |")
    if not rows:
        lines.append("| Серия ещё не выполнена | — | — | — | — | — | — | — |")
    return "\n".join(lines)


def lab6_bar_chart(runs, service, metric, panel_id, x, y, full_series=False):
    repeat_groups = lab6_repeat_groups(runs)
    if repeat_groups:
        rows = []
        for key, cycles in sorted(repeat_groups):
            values = lab6_repeat_values(cycles, service, metric)
            if len(values) != 3:
                continue
            label = f"{key[1]} / {key[2]} · {key[3]} VU · n={len(cycles)}"
            divisor = 1024**2 if metric == "ram_bytes" else 1
            rows.append("('" + label.replace("'", "''") + "', " +
                        ", ".join(format(sum(values[m])/len(values[m])/divisor, ".12g")
                                  for m in ("base", "trace", "debug")) + ")")
        chart = lab6_bar_chart([], service, metric, panel_id, x, y)
        chart["targets"][0]["rawSql"] = (
            'SELECT label AS "Фаза", base::double precision AS "Обычное логирование", '
            'tracing::double precision AS "С трассировкой", debug::double precision AS "Расширенное логирование" '
            'FROM (VALUES ' + (", ".join(rows) if rows else "('Нет сопоставимых данных', NULL, NULL, NULL)") +
            ') AS t(label, base, tracing, debug)')
        chart["description"] = "Среднее арифметическое средних за фазу по полным циклам последнего пакета."
        return chart
    excluded = lab6_incomplete_ramp_phases(runs) if full_series else set()
    groups = {}
    for run in runs:
        if not run.get("series") or run.get("status") != "completed" or run.get("origin") is None:
            continue
        try:
            summary = json.loads((run["path"].parent / "summary.json").read_text())
        except (OSError, ValueError):
            continue
        issues = summary.get("quality", {}).get("issues", [])
        if issues and not (full_series and run.get("profile") == "ramp" and
                           all(i.get("code") == "stale_container_metrics" for i in issues)):
            continue
        mode = ("trace" if run.get("tracing") == "on" and run.get("log_level") == "info" else
                "debug" if run.get("tracing") == "off" and run.get("log_level") == "debug" else
                "base" if run.get("tracing") == "off" and run.get("log_level") == "info" else None)
        if mode is None:
            continue
        comparison = run.get("comparison", {})
        fingerprint = json.dumps({k: comparison.get(k) for k in ("images", "source", "config", "cpu", "host", "fixture_date")}, sort_keys=True)
        for phase in summary.get("phases", []):
            if phase.get("kind") in ("warmup", "transition", "drain"):
                continue
            if full_series and run.get("profile") == "ramp" and phase["name"] in excluded:
                continue
            value = phase.get("resources", {}).get(service, {}).get(metric, {}).get("mean")
            if not isinstance(value, (int, float)) or not math.isfinite(value):
                continue
            key = (run["series"], run["profile"], phase["name"], phase.get("target"), fingerprint)
            groups.setdefault(key, {})[mode] = value / 1024**2 if metric == "ram_bytes" else value
    labels = {"steady": "Стабильная", "steady-errors10": "Ошибки 10%", "steady-errors20": "Ошибки 20%", "stress": "Стресс", "ramp": "Рост"}
    phases = {"measure": "измерение", "baseline": "до перегрузки", "overload": "перегрузка", "recovery": "восстановление"}
    rows = []
    series_count = len({key[0] for key, values in groups.items() if set(values) == {"base", "trace", "debug"}})
    profile_order = {"steady": 0, "steady-errors10": 1, "steady-errors20": 2, "stress": 3, "ramp": 4}
    for (series, profile, phase, target, _), values in sorted(
            groups.items(), key=lambda item: (profile_order.get(item[0][1], 9),
                item[0][3] if item[0][1] == "ramp" else 0, item[0][2])):
        if set(values) != {"base", "trace", "debug"}:
            continue
        label = f"{labels.get(profile, profile)} · {target} VU" if profile != "stress" else f"{phases.get(phase, phase).capitalize()} · {target} VU"
        if series_count > 1:
            label += f" · {series}"
        rows.append("('" + label.replace("'", "''") + "', " + ", ".join(format(values[k], '.12g') for k in ("base", "trace", "debug")) + ")")
    sql = ('SELECT label AS "Фаза", base::double precision AS "Обычное логирование", '
           'tracing::double precision AS "С трассировкой", debug::double precision AS "Расширенное логирование" '
           'FROM (VALUES ' + (", ".join(rows) if rows else "('Нет сопоставимых данных', NULL, NULL, NULL)") + ') AS t(label, base, tracing, debug)')
    datasource = {"type": "grafana-postgresql-datasource", "uid": "lab3-postgres"}
    service_title = {"app": "API", "db": "PostgreSQL", "prometheus": "Prometheus", "cadvisor": "cAdvisor"}.get(service, service)
    return {"id": panel_id, "type": "barchart", "title": ("CPU, %" if metric == "cpu_percent" else "Память, МиБ") + " · " + service_title,
            "description": "Среднее за фазу. Сравнение только трёх сопоставимых режимов; один прогон на режим.",
            "gridPos": {"x": x, "y": y, "w": 24, "h": 12}, "datasource": datasource,
            "targets": [{"refId": "A", "datasource": datasource, "editorMode": "code", "rawQuery": True, "format": "table", "rawSql": sql}],
            "options": {"xField": "Фаза", "orientation": "horizontal", "stacking": "none", "groupWidth": 0.7, "barWidth": 0.9,
                        "showValue": "auto", "legend": {"showLegend": True, "displayMode": "list", "placement": "bottom"}, "tooltip": {"mode": "multi"}},
            "fieldConfig": {"defaults": {"unit": "percent" if metric == "cpu_percent" else "none", "decimals": 2, "min": 0}, "overrides": []}}


def lab6_remaining_groups(runs):
    batches = {}
    for run in runs:
        if run.get("profile") != "lab6-remaining" or not run.get("batch") or run.get("status") != "completed":
            continue
        mode = {("off", "info"): "base", ("on", "info"): "trace", ("off", "debug"): "debug"}.get(
            (run.get("tracing"), run.get("log_level")))
        if not mode:
            continue
        try:
            summary = json.loads((run["path"].parent / "summary.json").read_text())
        except (OSError, ValueError):
            continue
        if summary.get("quality", {}).get("issues"):
            continue
        comparison = run.get("comparison", {})
        fingerprint = json.dumps({k: comparison.get(k) for k in
            ("images", "source", "config", "cpu", "host", "fixture_date", "plan")}, sort_keys=True)
        key = (run["batch"], fingerprint, run.get("cycle"))
        modes = batches.setdefault(key, {})
        modes[mode] = None if mode in modes else (run, summary)
    complete = {key: modes for key, modes in batches.items()
                if key[2] and set(modes) == {"base", "trace", "debug"} and all(modes.values())}
    if not complete:
        return []
    latest = max(complete, key=lambda key: max(r["to"] for r, _ in complete[key].values()))
    return [modes for key, modes in sorted(complete.items()) if key[:2] == latest[:2]]


def lab6_remaining_samples(runs):
    """Include compatible partial batches, retaining the actual count per mode."""
    from lab4lib.analysis import resources_window
    ignored = {"scripts/lab4-stand.py", "scripts/lab4lib/analysis.py",
               "scripts/lab4lib/tests/test_lab6_comparison.py"}
    candidates = []
    for run in runs:
        if run.get("profile") != "lab6-remaining" or run.get("status") != "completed" or not run.get("batch"):
            continue
        mode = {("off", "info"): "base", ("on", "info"): "trace", ("off", "debug"): "debug"}.get(
            (run.get("tracing"), run.get("log_level")))
        if not mode:
            continue
        try:
            summary = json.loads((run["path"].parent / "summary.json").read_text())
            if summary.get("quality", {}).get("issues"):
                continue
            comparison = run["comparison"]
            config = comparison.get("config", {})
            normalized = {k: comparison.get(k) for k in ("images", "source", "cpu", "host", "fixture_date", "plan")}
            normalized["config"] = {k: v for k, v in config.items() if k not in ignored}
            fingerprint = json.dumps(normalized, sort_keys=True)
            # Recalculate CPU from the same raw counter method for older short runs.
            with gzip.open(run["path"].parent / "prometheus.json.gz", "rt") as file:
                prom = json.load(file)
            if prom.get("rate_window_seconds") != 4:
                continue
            for phase in summary.get("phases", []):
                resources = resources_window(prom, run["origin"], phase["start"], phase["end"])
                for service, values in resources.items():
                    cpu = values.get("cpu_percent")
                    if cpu and cpu.get("count"):
                        phase.setdefault("resources", {}).setdefault(service, {})["cpu_percent"] = cpu
            candidates.append((run, mode, summary, fingerprint))
        except (OSError, ValueError, KeyError):
            continue
    if not candidates:
        return []
    latest = max(candidates, key=lambda item: item[0]["to"])[3]
    return [(run, mode, summary) for run, mode, summary, fp in candidates if fp == latest]


def lab6_remaining_chart(cycles, service, metric, panel_id, y):
    chart = lab6_bar_chart([], service, metric, panel_id, 0, y)
    rows = []
    profiles = (("Steady 10%", lambda n: n == "steady-errors10"),
                ("Steady 20%", lambda n: n == "steady-errors20"),
                ("Ramp", lambda n: n.startswith("ramp-step-")),
                ("Stress", lambda n: n in ("stress-baseline", "stress-overload", "stress-recovery")))
    for label, matches in profiles:
        samples = {mode: [] for mode in ("base", "trace", "debug")}
        for cycle in cycles:
            values = {}
            for mode in samples:
                phases = [p for p in cycle[mode][1].get("phases", []) if matches(p["name"])]
                parts = [(p["end"] - p["start"], p.get("resources", {}).get(service, {}).get(metric, {}).get("mean"))
                         for p in phases]
                if not parts or any(not isinstance(v, (int, float)) or not math.isfinite(v) for _, v in parts):
                    break
                values[mode] = sum(t * v for t, v in parts) / sum(t for t, _ in parts)
            if len(values) == 3:
                for mode in samples:
                    samples[mode].append(values[mode])
        if not samples["base"]:
            continue
        divisor = 1024**2 if metric == "ram_bytes" else 1
        rows.append("('" + label + "', " + ", ".join(
            format(sum(samples[m])/len(samples[m])/divisor, ".12g") for m in samples) + ")")
    chart["targets"][0]["rawSql"] = (
        'SELECT label AS "Профиль", base::double precision AS "Обычное логирование", '
        'tracing::double precision AS "С трассировкой", debug::double precision AS "Расширенное логирование" '
        'FROM (VALUES ' + (", ".join(rows) if rows else "('Нет сопоставимых данных', NULL, NULL, NULL)") +
        ') AS t(label, base, tracing, debug)')
    chart["options"]["xField"] = "Профиль"
    chart["gridPos"]["h"] = 20
    chart["title"] += f" · короткая серия, до {len(cycles)} циклов"
    chart["description"] = "Среднее по длительности фаз внутри цикла, затем среднее циклов. Только полные сопоставимые циклы."
    return chart


def lab6_pooled_chart(samples, service, metric, panel_id, y):
    chart = lab6_remaining_chart([], service, metric, panel_id, y)
    rows = []
    profiles = (("Steady 10%", lambda n: n == "steady-errors10"),
                ("Steady 20%", lambda n: n == "steady-errors20"),
                ("Ramp", lambda n: n.startswith("ramp-step-")),
                ("Stress", lambda n: n in ("stress-baseline", "stress-overload", "stress-recovery")))
    for label, matches in profiles:
        values = {mode: [] for mode in ("base", "trace", "debug")}
        for _, mode, summary in samples:
            phases = [p for p in summary.get("phases", []) if matches(p["name"])]
            parts = [(p["end"] - p["start"], p.get("resources", {}).get(service, {}).get(metric, {}).get("mean"))
                     for p in phases]
            if not parts or any(not isinstance(v, (int, float)) or not math.isfinite(v) for _, v in parts):
                continue
            values[mode].append(sum(t * v for t, v in parts) / sum(t for t, _ in parts))
        if not all(values.values()):
            continue
        divisor = 1024**2 if metric == "ram_bytes" else 1
        means = [sum(v)/len(v)/divisor for v in values.values()]
        rows.append("('" + label + "', " + ", ".join(format(v, ".12g") for v in means) + ")")
    chart["targets"][0]["rawSql"] = (
        'SELECT label AS "Профиль", base::double precision AS "Обычное логирование", '
        'tracing::double precision AS "С трассировкой", debug::double precision AS "Расширенное логирование" '
        'FROM (VALUES ' + (", ".join(rows) if rows else "('Нет сопоставимых данных', NULL, NULL, NULL)") +
        ') AS t(label, base, tracing, debug)')
    chart["title"] = chart["title"].split(" · короткая серия")[0] + " · все короткие прогоны"
    chart["description"] = "Среднее по совместимым прогонам с одинаковым весом."
    return chart


def lab6_combined_samples(runs):
    """Collect actual phase measurements from both displayed series."""
    modes = {("off", "info"): "base", ("on", "info"): "trace", ("off", "debug"): "debug"}
    samples = []
    for _, mode, summary in lab6_remaining_samples(runs):
        phases = summary.get("phases", [])
        for profile, selected in (
            ("steady-errors10", [p for p in phases if p["name"] == "steady-errors10"]),
            ("steady-errors20", [p for p in phases if p["name"] == "steady-errors20"]),
            ("ramp", [p for p in phases if p["name"].startswith("ramp-step-")]),
            ("stress", [p for p in phases if p["name"] in ("stress-baseline", "stress-overload", "stress-recovery")])):
            if selected:
                samples.append((mode, profile, selected))
    for run in lab6_full_series(runs):
        mode = modes.get((run.get("tracing"), run.get("log_level")))
        if not mode or run.get("status") != "completed":
            continue
        try:
            summary = json.loads((run["path"].parent / "summary.json").read_text())
        except (OSError, ValueError):
            continue
        issues = summary.get("quality", {}).get("issues", [])
        if issues and not (run["profile"] == "ramp" and all(i.get("code") == "stale_container_metrics" for i in issues)):
            continue
        profile = run["profile"]
        phases = [p for p in summary.get("phases", []) if p.get("kind") not in ("warmup", "transition", "drain")]
        if profile == "ramp":
            # Use the load levels present in both short and original series.
            excluded = lab6_incomplete_ramp_phases([run])
            # The final step can be incomplete in a different mode of the same suite.
            excluded |= lab6_incomplete_ramp_phases(lab6_full_series(runs))
            phases = [p for p in phases if p["name"] not in excluded]
        if phases:
            samples.append((mode, profile, phases))
    # Plain steady repeats remain available alongside the other four profiles.
    for run in runs:
        if run.get("profile") != "steady" or not run.get("batch") or run.get("status") != "completed":
            continue
        mode = modes.get((run.get("tracing"), run.get("log_level")))
        if not mode:
            continue
        try:
            summary = json.loads((run["path"].parent / "summary.json").read_text())
        except (OSError, ValueError):
            continue
        if summary.get("quality", {}).get("issues"):
            continue
        phases = [p for p in summary.get("phases", []) if p.get("kind") == "measure"]
        if phases:
            samples.append((mode, "steady", phases))
    return samples


def lab6_combined_chart(samples, service, metric, panel_id, y):
    chart = lab6_pooled_chart([], service, metric, panel_id, y)
    rows = []
    for profile, label in (("steady", "Steady"), ("steady-errors10", "Steady 10%"),
                           ("steady-errors20", "Steady 20%"), ("ramp", "Ramp"), ("stress", "Stress")):
        values = {mode: [] for mode in ("base", "trace", "debug")}
        for mode, name, phases in samples:
            if name != profile:
                continue
            parts = [(p["end"] - p["start"], p.get("resources", {}).get(service, {}).get(metric, {}).get("mean"))
                     for p in phases]
            if not parts or any(not isinstance(v, (int, float)) or not math.isfinite(v) for _, v in parts):
                continue
            values[mode].append(sum(t * v for t, v in parts) / sum(t for t, _ in parts))
        if not all(values.values()):
            continue
        divisor = 1024**2 if metric == "ram_bytes" else 1
        means = [sum(v)/len(v)/divisor for v in values.values()]
        rows.append("('" + label + "', " + ", ".join(format(v, ".12g") for v in means) + ")")
    chart["targets"][0]["rawSql"] = (
        'SELECT label AS "Профиль", base::double precision AS "Обычное логирование", '
        'tracing::double precision AS "С трассировкой", debug::double precision AS "Расширенное логирование" '
        'FROM (VALUES ' + (", ".join(rows) if rows else "('Нет сопоставимых данных', NULL, NULL, NULL)") +
        ') AS t(label, base, tracing, debug)')
    chart["title"] = chart["title"].replace(" · все короткие прогоны", "")
    chart["description"] = "Среднее доступных прогонов разных серий. Сборки и длительности могут различаться."
    return chart


def lab6_overview_chart(runs, service, metric, panel_id, y):
    """One group per profile, using equal-duration comparable phase coverage."""
    excluded = lab6_incomplete_ramp_phases(runs)
    modes = {("off", "info"): "base", ("on", "info"): "trace", ("off", "debug"): "debug"}
    profiles = (("steady", "Steady"), ("steady-errors10", "Steady 10%"),
                ("steady-errors20", "Steady 20%"), ("ramp", "Ramp"), ("stress", "Stress"))
    rows = []
    for profile, label in profiles:
        phases = {}
        for run in runs:
            if run.get("profile") != profile or run.get("status") != "completed":
                continue
            mode = modes.get((run.get("tracing"), run.get("log_level")))
            if not mode:
                continue
            try:
                summary = json.loads((run["path"].parent / "summary.json").read_text())
            except (OSError, ValueError):
                continue
            issues = summary.get("quality", {}).get("issues", [])
            if issues and not (profile == "ramp" and all(i.get("code") == "stale_container_metrics" for i in issues)):
                continue
            comparison = run.get("comparison", {})
            fingerprint = json.dumps({k: comparison.get(k) for k in
                ("images", "source", "config", "cpu", "host", "fixture_date", "plan")}, sort_keys=True)
            for phase in summary.get("phases", []):
                if phase.get("kind") in ("warmup", "transition", "drain") or (profile == "ramp" and phase["name"] in excluded):
                    continue
                value = phase.get("resources", {}).get(service, {}).get(metric, {}).get("mean")
                seconds = phase.get("end", 0) - phase.get("start", 0)
                if not isinstance(value, (int, float)) or not math.isfinite(value) or seconds <= 0:
                    continue
                key = (fingerprint, phase["name"], phase.get("target"), seconds)
                group = phases.setdefault(key, {})
                group[mode] = None if mode in group else value
        matching = [(key, values) for key, values in phases.items()
                    if all(values.get(mode) is not None for mode in ("base", "trace", "debug"))]
        # Never combine phases from different configurations.
        fingerprints = {key[0] for key, _ in matching}
        if len(fingerprints) != 1:
            continue
        duration = sum(key[3] for key, _ in matching)
        if not duration:
            continue
        divisor = 1024**2 if metric == "ram_bytes" else 1
        values = [sum(key[3] * v[mode] for key, v in matching) / duration / divisor
                  for mode in ("base", "trace", "debug")]
        rows.append("('" + label + "', " + ", ".join(format(v, ".12g") for v in values) + ")")
    chart = lab6_bar_chart([], service, metric, panel_id, 0, y)
    chart["gridPos"]["h"] = 20
    chart["targets"][0]["rawSql"] = (
        'SELECT label AS "Профиль", base::double precision AS "Обычное логирование", '
        'tracing::double precision AS "С трассировкой", debug::double precision AS "Расширенное логирование" '
        'FROM (VALUES ' + (", ".join(rows) if rows else "('Нет сопоставимых данных', NULL, NULL, NULL)") +
        ') AS t(label, base, tracing, debug)')
    chart["options"]["xField"] = "Профиль"
    chart["description"] = ("Среднее по длительности сопоставимых фаз полной серии. "
                            "Прогрев, переходы и неполный последний шаг Ramp исключены.")
    return chart


def lab6_pages(runs):
    """Create read-only dashboards; traces remain in Tempo, not dashboard JSON."""
    selection = ROOT / ".tools/lab6/comparison-series.json"
    selected = json.loads(selection.read_text()).get("series") if selection.exists() else None
    comparison_runs = [r for r in runs if r.get("series") == selected] if selected else []
    runs = [r for r in runs if r.get("series") in {LAB6_SELECTED_SERIES, selected}]
    series = [r for r in runs if r.get("series") and r.get("origin") is not None]
    traced = [r for r in series if r.get("tracing") == "on"]
    links = ["# Прогоны с трассировкой", "Выберите прогон: временной диапазон ниже применяется к таблице трасс.", ""]
    for run in traced:
        start = int(run["origin"] * 1000)
        end = int(run.get("ended", run["to"] / 1000) * 1000)
        links.append(f"- [{lab6_label(run)}](/d/mypills-testing-lab6-traces?from={start}&to={end})")
    links += ["", "Таблица показывает до 50 трасс за выбранный период. Нажмите Trace ID, чтобы открыть временную диаграмму операций."]
    common = {"schemaVersion": 41, "editable": False, "timezone": "Europe/Moscow", "tags": ["mypills", "testing-lab6"], "refresh": "", "time": {"from": "now-1h", "to": "now"}}
    tempo = {"type": "tempo", "uid": "testing-lab6-tempo"}
    traces = {**common, "uid": "mypills-testing-lab6-traces", "title": "ЛР №6 · Трассы",
        "panels": [
          {"id": 1, "type": "text", "title": "Выбор прогона", "gridPos": {"x": 0, "y": 0, "w": 24, "h": 9}, "options": {"mode": "markdown", "content": "\n".join(links)}},
          {"id": 2, "type": "table", "title": "Трассы выбранного периода", "datasource": tempo, "gridPos": {"x": 0, "y": 9, "w": 24, "h": 12},
           "targets": [{"refId": "A", "datasource": tempo, "queryType": "traceql", "query": '{ resource.service.name = "mypills-api" }', "limit": 50}],
           "fieldConfig": {"defaults": {}, "overrides": [{"matcher": {"id": "byName", "options": "Trace ID"}, "properties": [{"id": "links", "value": [{"title": "Открыть трассу", "url": "/d/mypills-testing-lab6-trace-detail?from=${__from}&to=${__to}&var-trace_id=${__value.raw}"}]}]}]}, "options": {"showHeader": True}}
        ]}
    detail = {**common, "uid": "mypills-testing-lab6-trace-detail", "title": "ЛР №6 · Трасса",
              "templating": {"list": [{"name": "trace_id", "label": "Trace ID", "type": "textbox", "query": "", "current": {"text": "", "value": ""}}]},
              "panels": [{"id": 1, "type": "traces", "title": "Время выполнения операций", "datasource": tempo,
                          "gridPos": {"x": 0, "y": 0, "w": 24, "h": 24},
                          "targets": [{"refId": "A", "datasource": tempo, "queryType": "traceql", "query": "$trace_id"}]}]}
    if series:
        traces["time"] = {"from": datetime.fromtimestamp(min(r["origin"] for r in series), timezone.utc).isoformat(),
                          "to": datetime.fromtimestamp(max(r["ended"] for r in series), timezone.utc).isoformat()}
    combined = []
    for run in comparison_runs:
        mode = {("off", "info"): "base", ("on", "info"): "trace", ("off", "debug"): "debug"}.get(
            (run.get("tracing"), run.get("log_level")))
        if not mode or run.get("status") != "completed":
            continue
        try:
            summary = json.loads((run["path"].parent / "summary.json").read_text())
        except (OSError, ValueError):
            continue
        if summary.get("quality", {}).get("issues"):
            continue
        phases = [p for p in summary.get("phases", []) if p.get("kind") not in ("warmup", "transition", "drain")]
        if phases:
            combined.append((mode, run["profile"], phases))
    compare = {**common, "uid": "mypills-testing-lab6-comparison", "title": "ЛР №6 · Сравнение ресурсов",
               "panels": [{"id": 1, "type": "text", "title": "Сравнение профилей",
                   "gridPos": {"x": 0, "y": 0, "w": 24, "h": 6},
                   "options": {"mode": "markdown", "content":
                       "Новая серия, средние по завершённым прогонам. "
                       "Внутри Ramp и Stress фазы взвешены по длительности. "
                       "Прогоны с проблемами качества исключены."}}]}
    for index, service in enumerate(("app", "db", "prometheus", "cadvisor")):
        for offset, metric in enumerate(("cpu_percent", "ram_bytes")):
            compare["panels"].append(lab6_combined_chart(combined, service, metric,
                100 + index * 2 + offset, 6 + index * 40 + offset * 20))
    full_suite = []
    for index, service in enumerate(("app", "db", "prometheus", "cadvisor")):
        compare["panels"].append({"id": 210 + index, "type": "text", "title": "Исходная серия по фазам · " +
            {"app": "API", "db": "PostgreSQL", "prometheus": "Prometheus", "cadvisor": "cAdvisor"}[service],
            "gridPos": {"x": 0, "y": 166 + index * 35, "w": 24, "h": 35},
            "options": {"mode": "markdown", "content": lab6_comparison(full_suite, service, full_series=True)}})
    for dashboard in (traces, detail, compare):
        dashboard["links"] = [{"title": "Трассы", "type": "link", "url": "/d/mypills-testing-lab6-traces"}, {"title": "Сравнение ресурсов", "type": "link", "url": "/d/mypills-testing-lab6-comparison"}, {"title": "Прогоны", "type": "link", "url": "/d/mypills-home"}]
    return traces, detail, compare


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
    lab6_runs = archive_runs(ROOT / "benchmark-results/lab6")
    lab6_view = copy.deepcopy(live)
    lab6_view["uid"] = "mypills-testing-lab6-live"
    lab6_view["title"] = "ЛР №6 · Текущий стенд"
    lab6_view["tags"] = ["mypills", "testing-lab6"]
    lab6_view["panels"].append({
        "id": 8001, "type": "timeseries", "title": "CPU средств общего мониторинга (%)",
        "gridPos": {"x": 0, "y": 100, "w": 12, "h": 8},
        "datasource": {"type": "prometheus", "uid": "${lab4_source}"},
        "targets": [{"refId": "A", "expr": '100 * sum by (container_label_com_docker_compose_service) (rate(container_cpu_usage_seconds_total{run_id="$run_id",container_label_com_docker_compose_project="mypills-monitoring"}[30s]))', "legendFormat": "{{container_label_com_docker_compose_service}}"}]
    })
    lab6_view["panels"].append({
        "id": 8002, "type": "timeseries", "title": "Память средств общего мониторинга (байты)",
        "gridPos": {"x": 12, "y": 100, "w": 12, "h": 8},
        "datasource": {"type": "prometheus", "uid": "${lab4_source}"},
        "targets": [{"refId": "A", "expr": 'sum by (container_label_com_docker_compose_service) (container_memory_working_set_bytes{run_id="$run_id",container_label_com_docker_compose_project="mypills-monitoring"})', "legendFormat": "{{container_label_com_docker_compose_service}}"}]
    })
    lab6_view["panels"].append({
        "id": 8003, "type": "text", "title": "Сравнение режимов по фазам",
        "gridPos": {"x": 0, "y": 110, "w": 24, "h": 16},
        "options": {"mode": "markdown", "content": lab6_comparison(lab6_runs)}
    })
    if os.getenv("LAB6_EXPERIMENT") == "1":
        live = lab6_view
        live["uid"] = "mypills-testing-lab6-live"
        live["title"] = "ЛР №6 · Текущий стенд"
        metadata = ROOT / "benchmark-results/lab6" / (live_run or "") / "run.json"
        if live_run and metadata.is_file():
            live["title"] = "ЛР №6 · Текущий: " + lab6_label(json.loads(metadata.read_text()))
        live["tags"] = ["mypills", "testing-lab6"]
        live["links"] = [{"title": "Трассы ЛР №6", "type": "link", "url": "/d/mypills-testing-lab6-traces", "targetBlank": True}]
        write_dashboard(out / "testing-lab6-live.json", live)
    else:
        write_dashboard(out / "lab4-live.json", live)
        latest_lab6 = next((run for run in lab6_runs if run.get("origin") is not None), None)
        if latest_lab6:
            saved = archive_view(lab6_view, latest_lab6)
            saved.update(uid="mypills-testing-lab6-live", title="ЛР №6 · Последний: " + lab6_label(latest_lab6), tags=["mypills", "testing-lab6"])
            saved["links"] = [{"title": "Трассы ЛР №6", "type": "link", "url": "/d/mypills-testing-lab6-traces", "targetBlank": True}]
            write_dashboard(out / "testing-lab6-live.json", saved)
    for page in lab6_pages(lab6_runs):
        write_dashboard(out / (page["uid"] + ".json"), page)
    # Independent saved views; never modify the Lab4 run files or their views.
    lab6_expected = set()
    for run in lab6_runs:
        view = archive_view(lab6_view, run)
        view.update(uid="testing-lab6-" + hashlib.sha256(run["run"].encode()).hexdigest()[:16],
                    title="ЛР №6 · " + lab6_label(run), tags=["mypills", "testing-lab6-run"])
        view["templating"]["list"][0].update(query="lab4-archive-prometheus", current={"text": "Lab4 Archive Prometheus", "value": "lab4-archive-prometheus"})
        path = archive_dir / (view["uid"] + ".json")
        lab6_expected.add(path.name)
        write_dashboard(path, view)
    for path in archive_dir.glob("testing-lab6-*.json"):
        if path.name not in lab6_expected:
            path.unlink()  # Remove generated views only; saved measurements remain untouched.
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
    lab6_lines = ["[Трассы](/d/mypills-testing-lab6-traces) · [Сравнение ресурсов](/d/mypills-testing-lab6-comparison)", ""]
    for heading, selected in (("Серия 23 декабря, 12:36–15:24 МСК", lab6_runs),):
        lab6_lines.extend([f"### {heading}", ""])
        for run in selected:
            uid = "testing-lab6-" + hashlib.sha256(run["run"].encode()).hexdigest()[:16]
            lab6_lines.append(f"- [{lab6_label(run)}](/d/{uid}?from={run['from']}&to={run['to']})")
        lab6_lines.append("")
    home["panels"][-1]["gridPos"]["y"] = 12 + max(12, len(lab6_lines) + 3)
    home["panels"].append({"id": 3, "type": "text", "title": "ЛР №6 по тестированию",
        "gridPos": {"x": 0, "y": 12, "w": 24, "h": max(12, len(lab6_lines) + 3)},
        "options": {"mode": "markdown", "content": "\n".join(lab6_lines)}})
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
    dashboard = "mypills-testing-lab6-live" if os.getenv("LAB6_EXPERIMENT") == "1" else "mypills-lab4-live"
    return f"http://127.0.0.1:{port}/d/{dashboard}?from=now-15m&to=now&refresh=5s"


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
    compose(port, "up", "-d", "--wait", "--wait-timeout", "120", "live-prometheus", "grafana", *(["lab6-tempo"] if os.getenv("LAB6_EXPERIMENT") == "1" else []))
    ensure_live_datasource(port)
    dashboard = "mypills-testing-lab6-live" if os.getenv("LAB6_EXPERIMENT") == "1" else "mypills-lab4-live"
    return f"http://127.0.0.1:{port}/d/{dashboard}?from=now-15m&to=now&refresh=5s"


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
    added = prepare_archive(runs + archive_runs(ROOT / "benchmark-results/lab6"), GENERATED / "prometheus")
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

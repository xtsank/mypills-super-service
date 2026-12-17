#!/usr/bin/env python3
"""Check the provisioned Lab4 dashboard against a completed functional smoke."""

import argparse
import json
import math
from pathlib import Path
import runpy
from urllib.parse import urlencode
from urllib.request import urlopen

ROOT = Path(__file__).resolve().parents[1]


def fetch(url):
    with urlopen(url, timeout=20) as response:
        return json.load(response)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--run", required=True)
    args = parser.parse_args()
    stand = runpy.run_path(str(ROOT / "scripts/lab4-stand.py"))
    out = stand["directory"](args.run)
    state = json.loads((out / "stand.json").read_text())
    endings = sorted(out.glob("smoke-*-ended.json"), key=lambda p: p.stat().st_mtime)
    if not endings:
        raise ValueError("Сначала выполните smoke с передачей метрик в Prometheus.")
    end_file = endings[-1]
    prefix = end_file.name.removesuffix("-ended.json")
    begin = json.loads((out / (prefix + "-started.json")).read_text())
    end = json.loads(end_file.read_text())["ended_unix"]
    start = begin["started_unix"]
    prometheus = f"http://127.0.0.1:{state['env']['LAB4_PROMETHEUS_PORT']}"
    grafana = f"http://127.0.0.1:{state['env']['LAB4_GRAFANA_PORT']}"
    shared = "LAB4_GRAFANA_IMAGE" not in state["env"]
    uid = "mypills-lab4-live" if shared else "mypills-lab4"
    if shared:
        prometheus = grafana + "/api/datasources/proxy/uid/lab4-prometheus"
    dashboard = fetch(grafana + "/api/dashboards/uid/" + uid)["dashboard"]
    if {p["id"] for p in dashboard["panels"] if 1 <= p["id"] <= 12} != set(range(1, 13)):
        raise ValueError("Не все 12 основных панелей опубликованы.")
    generator = runpy.run_path(str(ROOT / "lab4/monitoring/grafana/generate.py"))
    source = json.loads((ROOT / "lab4/monitoring/grafana/lab4.json").read_text())
    if source != generator["build"]():
        raise ValueError("lab4.json отличается от генератора; выполните generate.py.")
    panels = json.loads(json.dumps(source["panels"]).replace('"lab4-prometheus"', '"${lab4_source}"')) if shared else source["panels"]
    if dashboard["panels"] != panels:
        raise ValueError("Grafana ещё не загрузила актуальные панели.")
    window = f"{math.ceil(end - start + 20)}s"
    replacements = {"run_id": args.run, "test_id": begin["test_id"], "phase": ".*",
                    "operation": ".*", "outcome": "success", "db_mode": ".*", "__range": window}
    report = {"run": args.run, "test_id": begin["test_id"], "from_ms": int((start - 5) * 1000),
              "to_ms": int((end + 5) * 1000), "queries": [], "data": {}}
    for panel in dashboard["panels"]:
        if not panel.get("targets"):
            continue
        series = 0
        for target in panel["targets"]:
            expr = target["expr"]
            for key, value in replacements.items():
                expr = expr.replace("$" + key, value)
            params = {"query": expr}
            endpoint = "query" if target["instant"] else "query_range"
            if target["instant"]:
                params["time"] = end + 4
            else:
                params.update(start=start - 5, end=end + 5, step=2)
            data = fetch(prometheus + "/api/v1/" + endpoint + "?" + urlencode(params))
            if data["status"] != "success":
                raise ValueError(f"Ошибка PromQL панели {panel['id']}")
            result = data["data"]["result"]
            report["data"][f"{panel['id']}:{target['refId']}"] = result
            series += len(result)
        if 1 <= panel["id"] <= 12 and not series:
            raise ValueError(f"Нет данных для основной панели {panel['id']}")
        report["queries"].append({"id": panel["id"], "title": panel["title"], "series": series})

    cdf = []
    bucket_counts = []
    for item in report["data"]["12:A"]:
        number = float(item["value"][1])
        if not math.isfinite(number) or number < 0:
            raise ValueError("Некорректное значение распределения.")
        if item["metric"]["stat"] == "Накопленная доля, %":
            cdf.append((item["metric"]["interval"], number))
        else:
            bucket_counts.append(number)
    values = [number for _, number in sorted(cdf)]
    if len(values) != 12 or values != sorted(values) or not 99.99 <= values[-1] <= 100.01:
        raise ValueError("Накопленное распределение не монотонно или не заканчивается на 100%.")
    if len(bucket_counts) != 12 or sum(bucket_counts) <= 0:
        raise ValueError("Не заполнена обычная гистограмма.")

    vus = begin["vus"]
    if not report["data"]["2:B"]:
        raise ValueError("Нет событий выполняемых сессий.")
    for item in report["data"]["2:B"]:
        for _, value in item.get("values", []):
            if math.isfinite(float(value)) and not 0 <= float(value) <= vus:
                raise ValueError("Число сессий вышло за границы числа VU.")
    for panel_id in (3, 6):
        for key, result in report["data"].items():
            if key.startswith(f"{panel_id}:") and not any(
                    math.isfinite(float(value)) for series in result for _, value in series.get("values", [])):
                raise ValueError(f"Нет конечных значений перцентилей в {key}.")
    if shared:
        annotations = [json.loads(line) for line in (out / "annotations.jsonl").read_text().splitlines()]
        annotations = [event for event in annotations if start - 1 <= event["time"] / 1000 <= end + 1]
    else:
        annotations = fetch(grafana + "/api/annotations?" + urlencode({
            "dashboardUID": uid, "from": int((start - 1) * 1000), "to": int((end + 1) * 1000)}))
    if len(annotations) < 2:
        raise ValueError("Нет отметок начала и окончания smoke.")
    report["annotations"] = [{"time": a["time"], "text": a["text"]} for a in annotations]
    report["checks"] = {"main_panels": 12, "distribution_bins": 12, "cdf_monotonic": True,
                         "active_sessions_bounded": True, "phase_event_artifacts" if shared else "phase_annotations": True}
    report["url"] = (grafana + "/d/" + uid + "?" + urlencode({
        "from": report["from_ms"], "to": report["to_ms"], "var-run_id": args.run,
        "var-test_id": begin["test_id"]}))
    stand["save"](out / "dashboard-query-verification.json", report)
    print("12 основных панелей и диагностика: запросы выполнены, данные присутствуют.")
    print("Гистограмма, накопленная доля, границы активных сессий и отметки фаз: OK.")
    print(report["url"])


if __name__ == "__main__":
    main()

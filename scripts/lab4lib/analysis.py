from collections import Counter, defaultdict
from datetime import datetime
import gzip
import json
import math
import statistics


PERCENTILES = (50, 75, 90, 95, 99)


def stats(values):
    values = sorted(v for v in values if math.isfinite(v))
    if not values:
        return {"count": 0, "min": None, "max": None, "mean": None, "median": None,
                **{f"p{p}": None for p in PERCENTILES}}
    return {"count": len(values), "min": values[0], "max": values[-1],
            "mean": statistics.fmean(values), "median": statistics.median(values),
            **{f"p{p}": values[max(0, math.ceil(p / 100 * len(values)) - 1)] for p in PERCENTILES}}


def timestamp(text):
    return datetime.fromisoformat(text.replace("Z", "+00:00")).timestamp()


def read_samples(path, origin):
    data = {"http": [], "events": [], "sessions": [], "vus": [], "malformed": 0,
            "missing_start": 0, "native_requests": 0, "interrupted": 0, "script_errors": 0}
    if not path.exists():
        return data
    with path.open() as file:
        for line in file:
            try:
                record = json.loads(line)
                if record["type"] != "Point":
                    continue
                metric, sample = record["metric"], record["data"]
                time, value = timestamp(sample["time"]) - origin, sample["value"]
                tags = sample.get("tags") or {}
                if metric == "lab4_http_ms":
                    start = (sample.get("metadata") or {}).get("request_started_unix")
                    if start is None:
                        data["missing_start"] += 1
                        start = origin + time - value / 1000
                    data["http"].append({"time": time, "start": float(start) - origin, "ms": value,
                        "operation": tags["operation"], "outcome": tags["outcome"],
                        "business": tags.get("business") == "true", "intentional": tags.get("intentional") == "true"})
                elif metric in ("lab4_sessions_started", "lab4_sessions_finished") and value:
                    data["events"].append((time, value if metric.endswith("started") else -value, tags["kind"]))
                elif metric == "lab4_session_ms":
                    data["sessions"].append({"time": time, "start": time - value / 1000,
                                              "ms": value, "outcome": tags["outcome"], "kind": tags["kind"]})
                elif metric == "vus":
                    data["vus"].append((time, value))
                elif metric == "http_reqs":
                    data["native_requests"] += value
                elif metric == "lab4_script_errors":
                    data["script_errors"] += value
            except (ValueError, KeyError, TypeError):
                data["malformed"] += 1
    for key in ("http", "sessions"):
        data[key].sort(key=lambda p: p["time"])
    for key in ("events", "vus"):
        data[key].sort()
    # One iteration is exactly one session. A forced stop can cut its finally block.
    data["interrupted"] = max(0, sum(delta for _, delta, _ in data["events"]))
    return data


def rate_bins(requests, begin, end, width=10):
    bins = []
    for index in range(max(0, math.ceil((end - begin) / width))):
        lo, hi = begin + index * width, min(end, begin + (index + 1) * width)
        rows = [r for r in requests if lo <= r["time"] < hi]
        counts = Counter(r["outcome"] for r in rows)
        bins.append({"start": lo, "end": hi, "partial": hi - lo < width, "requests": len(rows),
            "rps": len(rows) / (hi - lo),
            "success_rps": counts["success"] / (hi - lo),
            "expected_error_rps": counts["expected_error"] / (hi - lo),
            "unexpected_error_rps": counts["unexpected_error"] / (hi - lo),
            "useful_rps": sum(r["business"] and r["outcome"] == "success" for r in rows) / (hi - lo)})
    return bins


def window(requests, begin, end):
    completed = [r for r in requests if begin <= r["time"] < end]
    full = [r for r in completed if r["start"] >= begin]
    counts = Counter(r["outcome"] for r in completed)
    business = [r for r in completed if r["business"]]
    correct = [r for r in completed if not r["intentional"]]
    bins = rate_bins(requests, begin, end)
    result = {"start": begin, "end": end, "requests": len(completed), "counts": dict(counts),
        "business_requests": len(business), "injected": sum(r["intentional"] for r in business),
        "actual_error_percent": 100 * sum(r["intentional"] for r in business) / len(business) if business else None,
        "unexpected_error_rate": counts["unexpected_error"] / len(completed) if completed else None,
        "correct_action_error_rate": sum(r["outcome"] == "unexpected_error" for r in correct) / len(correct) if correct else None,
        "latency_ms": stats([r["ms"] for r in full if r["outcome"] == "success"]),
        "latency_by_outcome_ms": {outcome: stats([r["ms"] for r in full if r["outcome"] == outcome])
                                  for outcome in ("success", "expected_error", "unexpected_error")},
        "cross_boundary_requests": len(completed) - len(full), "rps_bins": bins,
        "rps": {name: stats([b[name] for b in bins if not b["partial"]])
                for name in ("rps", "success_rps", "expected_error_rps", "unexpected_error_rps", "useful_rps")},
        "operations": {}}
    for operation in sorted({r["operation"] for r in completed}):
        rows = [r for r in completed if r["operation"] == operation]
        result["operations"][operation] = {"requests": len(rows),
            "counts": dict(Counter(r["outcome"] for r in rows)),
            "latency_ms": stats([r["ms"] for r in rows if r["start"] >= begin and r["outcome"] == "success"])}
    result["stable"] = bool(result["latency_ms"]["count"] and result["latency_ms"]["p95"] <= 1000 and
                            result["unexpected_error_rate"] is not None and result["unexpected_error_rate"] < .01)
    return result


def recovery(requests, begin, end, vus, normal):
    streak = 0
    windows = []
    for lo in range(int(begin), int(end) - 9, 10):
        current = window(requests, lo, lo + 10)
        observed = [value for t, value in vus if lo <= t < lo + 10]
        current["vus_normal"] = bool(observed) and max(observed) <= normal
        windows.append(current)
        streak = streak + 1 if current["stable"] and current["vus_normal"] else 0
        if streak == 3:
            return {"seconds": lo + 10 - begin, "observed": True, "windows": windows}
    return {"seconds": None, "observed": False, "limit_seconds": end - begin, "windows": windows}


def counter_delta(values, begin, end):
    values = [(float(t), float(v)) for t, v in values if math.isfinite(float(v))]
    before = [v for t, v in values if t <= begin]
    previous = before[-1] if before else None
    total = 0
    for time, value in values:
        if not begin < time <= end:
            continue
        if previous is not None:
            total += value - previous if value >= previous else value
        previous = value
    return total


def histogram_quantiles(buckets):
    buckets = sorted(buckets)
    total = buckets[-1][1] if buckets else 0
    result = {"count": total, "approximate": True,
              "buckets": [["+Inf" if math.isinf(b) else b, c] for b, c in buckets],
              **{f"p{p}": None for p in PERCENTILES}}
    if total <= 0:
        return result
    if any(buckets[i][1] > buckets[i+1][1] + 1e-8 for i in range(len(buckets)-1)):
        result["invalid"] = "non_monotonic_buckets"
        return result
    for percentile in PERCENTILES:
        target = total * percentile / 100
        previous_bound, previous_count = 0, 0
        for bound, count in buckets:
            if count >= target:
                result[f"p{percentile}"] = (previous_bound if math.isinf(bound) else previous_bound +
                    (bound - previous_bound) * (target - previous_count) / (count - previous_count))
                break
            previous_bound, previous_count = bound, count
    # JSON must not contain Infinity, even for the histogram's final boundary.
    result["buckets"] = [["+Inf" if math.isinf(b) else b, c] for b, c in buckets]
    return result


def sql_window(prom, origin, begin, end):
    grouped = defaultdict(list)
    for series in prom.get("series", {}).get("sql_buckets", []):
        labels = series["metric"]
        if labels["outcome"] != "success":
            continue
        bound = float(labels["le"])
        count = counter_delta(series.get("values", []), origin + begin, origin + end)
        grouped[labels["mode"]].append((bound, count))
    result = {mode: histogram_quantiles(buckets) for mode, buckets in grouped.items()}
    for series in prom.get("series", {}).get("sql_sum", []):
        labels = series["metric"]
        current = result.get(labels["mode"])
        if labels["outcome"] == "success" and current:
            total_seconds = counter_delta(series.get("values", []), origin + begin, origin + end)
            current["mean_seconds"] = total_seconds / current["count"] if current["count"] else None
    return result


def sql_rates(prom, origin, begin, end):
    bins = []
    for index in range(max(0, math.ceil((end - begin) / 10))):
        lo, hi = begin + index * 10, min(end, begin + (index + 1) * 10)
        current = {"start": lo, "end": hi, "partial": hi - lo < 10}
        for series in prom.get("series", {}).get("sql_count", []):
            label = series["metric"]
            current[label["mode"] + "_" + label["outcome"]] = counter_delta(
                series.get("values", []), origin + lo, origin + hi) / (hi - lo)
        bins.append(current)
    return {"bins": bins, "stats": {key: stats([b[key] for b in bins if key in b and not b["partial"]])
            for key in sorted({k for b in bins for k in b if k not in ("start", "end", "partial")})}}


def resources_window(prom, origin, begin, end):
    result = defaultdict(dict)
    for name in ("cpu_percent", "ram_bytes", "rss_bytes", "cache_bytes", "disk_read_bps", "disk_write_bps", "network_rx_bps", "network_tx_bps"):
        for series in prom.get("series", {}).get(name, []):
            service = series["metric"].get("container_label_com_docker_compose_service", "unknown")
            # Rate windows fully inside a phase; RAM is an instantaneous gauge.
            lo = begin if name in ("ram_bytes", "rss_bytes", "cache_bytes") else begin + prom.get("rate_window_seconds", 10)
            values = [float(v) for t,v in series.get("values", []) if origin + lo <= t < origin + end]
            result[service][name] = stats(values)
    if prom.get("rate_window_seconds") == 4:
        # Short phases may contain too few evaluations of rate(...[4s]).
        # Use the CPU counter delta between scrapes inside the phase.
        rates = defaultdict(list)
        for series in prom.get("series", {}).get("raw_resources", []):
            labels = series["metric"]
            if labels.get("__name__") != "container_cpu_usage_seconds_total":
                continue
            service = labels.get("container_label_com_docker_compose_service", "unknown")
            points = [(float(t), float(v)) for t, v in series.get("values", [])
                      if origin + begin <= float(t) < origin + end]
            if len(points) < 2 or points[-1][0] <= points[0][0]:
                continue
            delta = sum(b[1] - a[1] if b[1] >= a[1] else b[1] for a, b in zip(points, points[1:]))
            rates[service].append(100 * delta / (points[-1][0] - points[0][0]))
        for service, values in rates.items():
            result[service]["cpu_percent"] = stats([sum(values)])
    return dict(result)


def analyze(out):
    meta = json.loads((out / "run.json").read_text())
    schedule = meta["plan"]
    origin = meta.get("origin")
    if origin is None:
        raise ValueError("Нагрузка не началась: нет временной привязки; см. run.json и журналы.")
    data = read_samples(out / "results/samples.jsonl", origin)
    prom = {"series": {}, "errors": {"export": "not available"}}
    if (out / "prometheus.json.gz").exists():
        with gzip.open(out / "prometheus.json.gz", "rt") as file:
            prom = json.load(file)
    quality = {"issues": [], "warnings": []}
    for name, value in [("malformed_samples", data["malformed"]), ("missing_request_start", data["missing_start"]),
                        ("unclassified_requests", data["native_requests"] - len(data["http"])),
                        ("script_errors", data["script_errors"])]:
        if value:
            quality["issues"].append({"code": name, "count": value})
    if meta["status"] != "completed":
        quality["issues"].append({"code": "incomplete_run", "status": meta["status"]})
    if prom.get("errors"):
        quality["issues"].append({"code": "metric_export", "details": prom["errors"]})
    if meta.get("errors"):
        quality["issues"].append({"code": "pipeline_errors", "details": meta["errors"]})
    observed_end = min(schedule["duration_seconds"], meta.get("ended", origin) - origin)
    if observed_end < schedule["duration_seconds"] - 1:
        quality["issues"].append({"code": "short_measurement", "observed_seconds": observed_end})
    for series in prom.get("series", {}).get("up", []):
        if any(float(v) != 1 for t, v in series.get("values", []) if origin <= t <= origin + observed_end):
            target = quality["warnings"] if series["metric"].get("job") == "mypills-api" else quality["issues"]
            target.append({"code": "scrape_failed", "job": series["metric"].get("job")})
    for container in meta.get("containers", []):
        if container["service"] == "k6" and container["state"].get("OOMKilled"):
            quality["issues"].append({"code": "generator_oom"})
        elif container["service"] in ("prometheus", "grafana", "cadvisor") and (
                container["state"].get("OOMKilled") or not container["state"].get("Running")):
            quality["issues"].append({"code": "monitor_stopped", "service": container["service"]})
        elif container["service"] in ("app", "db") and not container["state"].get("Running"):
            quality["warnings"].append({"code": "target_stopped", "service": container["service"]})
    if data["interrupted"]:
        quality["warnings"].append({"code": "interrupted_iterations", "count": data["interrupted"]})
    services = ("app", "db", "k6", "prometheus", "cadvisor")
    if meta.get("monitoring_mode") != "shared":
        services += ("grafana",)  # Legacy runs included an isolated Grafana container.
    for service in services:
        memory = [x for x in prom.get("series", {}).get("ram_bytes", [])
                  if x["metric"].get("container_label_com_docker_compose_service") == service]
        if not memory:
            quality["issues"].append({"code": "missing_resource_metrics", "service": service})
        elif not schedule["validation_only"]:
            times = sorted({float(t) for x in memory for t, v in x.get("values", [])
                            if math.isfinite(float(v)) and origin <= float(t) <= origin + observed_end})
            boundaries = [origin, *times, origin + observed_end]
            if max((b-a for a,b in zip(boundaries, boundaries[1:])), default=observed_end) > 10:
                quality["issues"].append({"code": "resource_gap_over_10s", "service": service})
    for series in prom.get("series", {}).get("raw_resources", []):
        labels = series["metric"]
        if (labels.get("container_label_com_docker_compose_service") == "k6" and
                labels.get("name") != f'mypills-lab4-{meta["run"]}-load'):
            continue  # Older exports may also contain removed prepare/version containers.
        if series["metric"].get("__name__") == "container_last_seen" and any(
                float(t) - float(v) > 10 for t, v in series.get("values", [])
                if origin <= float(t) <= origin + observed_end):
            quality["issues"].append({"code": "stale_container_metrics", "service": series["metric"].get("container_label_com_docker_compose_service")})
    phases = []
    for phase in schedule["phases"]:
        current = window(data["http"], phase["start"], phase["end"])
        current.update({"name": phase["name"], "kind": phase["kind"], "target": phase["target"],
                        "sql": sql_window(prom, origin, phase["start"], phase["end"]),
                        "sql_rates": sql_rates(prom, origin, phase["start"], phase["end"]),
                        "resources": resources_window(prom, origin, phase["start"], phase["end"])})
        if schedule["profile"] == "ramp" and phase["kind"] == "measure":
            current["evaluation"] = window(data["http"], max(phase["start"], phase["end"] - (2 if schedule["validation_only"] else 40)), phase["end"])
            evaluation = current["evaluation"]
            observed_vus = [v for t,v in data["vus"] if evaluation["start"] <= t < evaluation["end"]]
            evaluation["actual_vus"] = stats(observed_vus)
            if not observed_vus or min(observed_vus) != phase["target"] or max(observed_vus) != phase["target"]:
                evaluation["stable"] = False
                quality["issues"].append({"code": "ramp_target_not_observed", "phase": phase["name"]})
        phases.append(current)
    measured = [p for p in schedule["phases"] if p["kind"] not in ("warmup", "transition")]
    rows = [r for r in data["http"] if any(p["start"] <= r["time"] < p["end"] for p in measured)]
    latencies = [r["ms"] for r in rows if r["outcome"] == "success" and
                 any(p["start"] <= r["start"] and r["time"] < p["end"] for p in measured)]
    kinds = Counter(s["kind"] for s in data["sessions"] if s["outcome"] == "completed" and
                    any(p["start"] <= s["start"] and s["time"] < p["end"] for p in measured))
    if len(latencies) < 1000:
        quality["warnings"].append({"code": "small_tail_sample", "successful_latency_samples": len(latencies)})
    if schedule["validation_only"]:
        quality["warnings"].append({"code": "validation_only_not_capacity_measurement"})
    generator_quota = next((c.get("cpu_quota", 2 * 10**9) / 10**9
                            for c in meta.get("containers", []) if c["service"] == "k6"), 2)
    if any(float(v) >= 90 * generator_quota for s in prom.get("series", {}).get("cpu_percent", [])
           if s["metric"].get("container_label_com_docker_compose_service") == "k6"
           for t,v in s.get("values", []) if origin <= t <= origin + schedule["duration_seconds"]):
        quality["issues"].append({"code": "generator_cpu_near_quota"})
    result = {"version": 1, "run": meta["run"], "profile": schedule["profile"], "repeat": meta["repeat"],
        "status": meta["status"], "validation_only": schedule["validation_only"], "quality": quality,
        "measured_requests": len(rows), "counts": dict(Counter(r["outcome"] for r in rows)),
        "latency_ms": stats(latencies), "completed_session_mix": dict(kinds), "phases": phases,
        "sessions_ms": stats([s["ms"] for s in data["sessions"] if any(
            p["start"] <= s["start"] and s["time"] < p["end"] for p in measured)]),
        "interrupted_iterations": data["interrupted"]}
    result["session_outcomes"] = dict(Counter(s["outcome"] for s in data["sessions"] if any(
        p["start"] <= s["start"] and s["time"] < p["end"] for p in measured)))
    if schedule["profile"] == "stress":
        recovery_phase = next(p for p in schedule["phases"] if p["name"] == "recovery")
        result["recovery"] = recovery(data["http"], recovery_phase["start"], recovery_phase["end"], data["vus"], schedule["normal"])
        result["overload_observed"] = not next(p for p in phases if p["name"] == "overload")["stable"]
    result["eligible_for_capacity"] = (not schedule["validation_only"] and not quality["issues"]
                                       and schedule["profile"] != "ramp-linear")
    return result, data, prom


def markdown(summary):
    lines = [f"# ЛР №4 — {summary['run']}", "", f"Профиль: `{summary['profile']}`, повтор {summary['repeat']}; статус: **{summary['status']}**.", ""]
    if summary["validation_only"]:
        lines += ["**Функциональная проверка инструментов. Не результат нагрузочных испытаний.**", ""]
    lines += [f"Запросов в измеряемых фазах: {summary['measured_requests']}. Исходы: `{summary['counts']}`.",
              "Прогрев, переходы и завершение исключены из общих итогов. HTTP-перцентили — ближайший ранг; SQL — оценка по гистограмме.", "",
              "| Фаза | VU | Запросы | p50, мс | p95, мс | p99, мс | Неожиданные ошибки | Ошибочные действия |", "| --- | --- | --- | --- | --- | --- | --- | --- |"]
    def fmt(value):
        return "нет данных" if value is None else f"{value:.3g}"
    for phase in summary["phases"]:
        latency = phase["latency_ms"]
        lines.append(f"| {phase['name']} | {phase['target']} | {phase['requests']} | {fmt(latency['p50'])} | {fmt(latency['p95'])} | {fmt(latency['p99'])} | {fmt(phase['unexpected_error_rate'])} | {fmt(phase['actual_error_percent'])}% |")
    lines += ["", "## Проверка устойчивости", ""]
    for phase in summary["phases"]:
        if "evaluation" in phase:
            value = phase["evaluation"]
            lines.append(f"- {phase['name']}: {'критерии выполнены' if value['stable'] else 'критерии не выполнены'}, наблюдений задержки {value['latency_ms']['count']}.")
    if "recovery" in summary:
        lines.append(f"Восстановление: {summary['recovery']['seconds']} с." if summary["recovery"]["observed"] else "Восстановление в отведённое время не подтверждено.")
    lines += ["", "## Качество и ограничения", "", "```json", json.dumps(summary["quality"], ensure_ascii=False, indent=2), "```", "",
              "Полные p50/p75/p90/p95/p99, RPS, операции и ресурсы по фазам: [summary.json](summary.json).", "",
              "## Графики", ""]
    return lines

#!/usr/bin/env python3
"""Merge CI-only Allure 2 histories across branches, without duplicate runs."""
import argparse
from collections import Counter
from copy import deepcopy
from datetime import datetime
import json
from pathlib import Path
import re
from zipfile import ZipFile

TREND_FILES = (
    "history-trend.json", "duration-trend.json",
    "retry-trend.json", "categories-trend.json",
)
HISTORY_LIMIT = 20  # Allure 2's native history window.


def timestamp_ms(value):
    return int(datetime.fromisoformat(value.replace("Z", "+00:00")).timestamp() * 1000)


def run_id(url):
    match = re.search(r"/actions/runs/(\d+)(?:[#/?]|$)", url or "")
    return int(match.group(1)) if match else None


def read_archive(path):
    # Read only JSON entries, without extracting paths supplied by the ZIP.
    with ZipFile(path) as archive:
        result = {}
        for name in (*TREND_FILES, "history.json"):
            entries = [item for item in archive.infolist() if Path(item.filename).name == name]
            if len(entries) != 1:
                raise ValueError(f"Expected exactly one {name} in the history archive")
            if entries[0].file_size > 50 * 1024 * 1024:
                raise ValueError("Allure history file is unexpectedly large")
            result[name] = json.loads(archive.read(entries[0]))
        return result


def merge_histories(sources, destination):
    trends = {name: {} for name in TREND_FILES}
    own_points = {name: {} for name in TREND_FILES}
    histories = {}
    for source in sorted(sources, key=lambda source: source["run_number"]):
        bundle = read_archive(source["archive"])
        identity = int(source["run_id"])
        number = source["run_number"]
        url = source["url"]
        start = timestamp_ms(source["created_at"]) - 60_000
        stop = timestamp_ms(source["updated_at"]) + 60_000
        own_count = 0
        for history_id, test in bundle["history.json"].items():
            for original in test.get("items", []):
                item = deepcopy(original)
                item_run = run_id(item.get("reportUrl"))
                if item_run is None:
                    # Legacy archives contain local history. Only import the
                    # current CI run, never guess which local point was a build.
                    if not start <= item["time"]["start"] <= stop:
                        continue
                    item_run = identity
                    item["reportUrl"] = url
                if item_run == identity:
                    own_count += 1
                histories.setdefault(history_id, {})[item["uid"]] = item
        expected = bundle["history-trend.json"][0]["data"]["total"]
        if own_count != expected:
            raise ValueError(f"CI #{number}: found {own_count} test records, expected {expected}")

        for name in TREND_FILES:
            points = bundle[name]
            if not points:
                raise ValueError(f"CI #{number}: empty {name}")
            # Keep identified points from newer cumulative snapshots, even if
            # their original artifacts have since expired.
            for point in points:
                previous_id = run_id(point.get("reportUrl"))
                if previous_id is not None:
                    trends[name][previous_id] = deepcopy(point)
            own = deepcopy(points[0])
            own.update(buildOrder=number, reportUrl=url,
                       reportName=f"CI #{number} · {source['branch']}")
            own_points[name][identity] = own

    destination = Path(destination)
    destination.mkdir(parents=True, exist_ok=True)
    for name in TREND_FILES:
        trends[name].update(own_points[name])
        ordered = sorted(trends[name].values(), key=lambda point: point["buildOrder"], reverse=True)
        (destination / name).write_text(json.dumps(ordered[:HISTORY_LIMIT]))
    history = {}
    for identity, by_uid in histories.items():
        items = sorted(by_uid.values(), key=lambda item: item["time"]["start"], reverse=True)[:HISTORY_LIMIT]
        counts = Counter(item["status"] for item in items)
        history[identity] = {
            "statistic": {**{status: counts[status] for status in ("failed", "broken", "skipped", "passed", "unknown")}, "total": len(items)},
            "items": items,
        }
    (destination / "history.json").write_text(json.dumps(history))
    count = len(trends["history-trend.json"])
    print(f"Restored {min(count, HISTORY_LIMIT)} CI history points from {len(sources)} artifacts")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("manifest", type=Path)
    parser.add_argument("destination", type=Path)
    args = parser.parse_args()
    merge_histories(json.loads(args.manifest.read_text()), args.destination)


if __name__ == "__main__":
    main()

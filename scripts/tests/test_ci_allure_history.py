import importlib.util
import json
from pathlib import Path
import tempfile
import unittest
from zipfile import ZipFile

SPEC = importlib.util.spec_from_file_location("ci_history", Path(__file__).parents[1] / "merge-ci-allure-history.py")
history = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(history)


class CumulativeHistoryTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.output = self.root / "merged"

    def source(self, number, *, branch="lab5-testing", legacy=False, older=None, local=False, identified=False):
        # Runs intentionally have identical pass counts; identity must not be
        # deduced from the trend JSON's contents.
        start = 1_798_000_000_000 + number * 3_600_000
        uid = f"test-{number}"
        url = f"https://github.com/xtsank/mypills-super-service/actions/runs/{number}"
        item = {"uid": uid, "status": "passed", "time": {"start": start, "stop": start + 500, "duration": 500}}
        if identified:
            item["reportUrl"] = url
        bundle = {"history.json": {"stable-test": {"items": [item], "statistic": {"passed": 1, "total": 1}}}}
        points = {
            "history-trend.json": {"data": {"passed": 1, "total": 1}},
            "duration-trend.json": {"data": {"duration": 500}},
            "retry-trend.json": {"data": {"run": 1, "retry": 0}},
            "categories-trend.json": {"data": {}},
        }
        if older:
            bundle["history.json"]["stable-test"]["items"].extend(older["history.json"]["stable-test"]["items"])
        if local:
            bundle["history.json"]["stable-test"]["items"].append({
                "uid": "local-test", "status": "failed", "time": {"start": 1, "stop": 2, "duration": 1}})
        for name, point in points.items():
            bundle[name] = [point] + (older[name] if older else [])
        archive = self.root / f"{number}.zip"
        with ZipFile(archive, "w") as output:
            for name, value in bundle.items():
                output.writestr("history/" + name, json.dumps(value))
        from datetime import datetime, timezone
        source = {"run_id": number, "run_number": number, "branch": branch, "url": url,
                  "artifact_name": "allure-history" if legacy else "allure-history-ci",
                  "created_at": datetime.fromtimestamp(start / 1000, timezone.utc).isoformat(),
                  "updated_at": datetime.fromtimestamp((start + 1000) / 1000, timezone.utc).isoformat(),
                  "archive": str(archive)}
        return source, bundle

    def read(self, name):
        return json.loads((self.output / name).read_text())

    def test_change_of_branch_preserves_distinct_runs_with_equal_results(self):
        old, _ = self.source(8, branch="lab2-testing")
        middle, _ = self.source(12, branch="lab4-testing")
        latest, _ = self.source(13)
        history.merge_histories([latest, old, middle], self.output)
        self.assertEqual([13, 12, 8], [point["buildOrder"] for point in self.read("history-trend.json")])
        self.assertEqual(3, self.read("history.json")["stable-test"]["statistic"]["total"])

    def test_restored_snapshots_do_not_duplicate_runs_or_test_items(self):
        old, _ = self.source(8, branch="lab2-testing")
        history.merge_histories([old], self.output)
        snapshot = {name: self.read(name) for name in (*history.TREND_FILES, "history.json")}
        latest, _ = self.source(13, older=snapshot, identified=True)
        history.merge_histories([latest, old], self.output)
        self.assertEqual([13, 8], [point["buildOrder"] for point in self.read("history-trend.json")])
        self.assertEqual(2, len(self.read("history.json")["stable-test"]["items"]))
        # The snapshot also preserves run 8 when its original artifact expires.
        history.merge_histories([latest], self.output)
        self.assertEqual([13, 8], [point["buildOrder"] for point in self.read("history-trend.json")])

    def test_legacy_archive_does_not_import_local_executions(self):
        old, _ = self.source(4, branch="lab2-testing", legacy=True, local=True)
        history.merge_histories([old], self.output)
        items = self.read("history.json")["stable-test"]["items"]
        self.assertEqual(["test-4"], [item["uid"] for item in items])
        self.assertEqual(old["url"], items[0]["reportUrl"])

    def test_missing_test_records_fail_instead_of_silently_resetting_history(self):
        old, bundle = self.source(8)
        bundle["history-trend.json"][0]["data"]["total"] = 2
        with ZipFile(old["archive"], "w") as output:
            for name, value in bundle.items():
                output.writestr(name, json.dumps(value))
        with self.assertRaisesRegex(ValueError, "found 1 test records, expected 2"):
            history.merge_histories([old], self.output)

    def test_all_current_runs_survive_the_next_cumulative_snapshot(self):
        sources = [self.source(number, branch="previous-lab")[0] for number in range(4, 15)]
        history.merge_histories(sources, self.output)
        snapshot = {name: self.read(name) for name in (*history.TREND_FILES, "history.json")}
        next_run, _ = self.source(15, older=snapshot, identified=True)
        # Only the newest artifact remains available: it must carry the old
        # lab runs AND the existing lab5 runs 13 and 14 into the next report.
        history.merge_histories([next_run], self.output)
        self.assertEqual(list(range(15, 3, -1)), [point["buildOrder"] for point in self.read("history-trend.json")])
        self.assertEqual(12, len(self.read("history.json")["stable-test"]["items"]))

    def test_native_twenty_run_window_is_preserved(self):
        sources = [self.source(number)[0] for number in range(1, 23)]
        history.merge_histories(sources, self.output)
        self.assertEqual(list(range(22, 2, -1)), [point["buildOrder"] for point in self.read("history-trend.json")])
        self.assertEqual(20, len(self.read("history.json")["stable-test"]["items"]))


if __name__ == "__main__":
    unittest.main()

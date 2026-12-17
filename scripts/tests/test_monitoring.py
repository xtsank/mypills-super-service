import importlib.util
import json
from pathlib import Path
import tempfile
import sys
import unittest
from unittest.mock import patch

SPEC = importlib.util.spec_from_file_location("monitoring", Path(__file__).resolve().parents[1] / "monitoring.py")
monitoring = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(monitoring)
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from lab4lib import runner


def container(project, lab, service, **extra):
    filename = monitoring.SOURCES[lab][0]
    labels = {
        monitoring.LABEL + "project": project,
        monitoring.LABEL + "service": service,
        monitoring.LABEL + "project.config_files": f"{monitoring.ROOT}/docker-compose.yaml,{monitoring.ROOT}/{filename}",
    }
    labels.update(extra)
    return {"id": f"{project}-{service}", "name": f"/{project}-{service}-1", "labels": labels, "networks": {}}


class MonitoringTest(unittest.TestCase):
    def test_new_lab4_run_keeps_the_persistent_source_connected(self):
        grafana = container("mypills-monitoring", "lab4", "grafana")
        grafana["networks"][monitoring.NETWORK] = {"Aliases": ["grafana"]}
        old = container("old-run", "lab4", "prometheus")
        old["networks"][monitoring.NETWORK] = {"Aliases": ["lab4-prometheus"]}
        new = container("new-run", "lab4", "prometheus")
        new["networks"][monitoring.NETWORK] = {"Aliases": ["prometheus"]}
        unrelated = container("web", "lab5", "prometheus")
        unrelated["networks"][monitoring.NETWORK] = {"Aliases": ["lab5-prometheus"]}
        with patch.object(monitoring, "containers", return_value=[grafana, old, new, unrelated]), \
                patch.object(monitoring, "docker", return_value="127.0.0.1:3010") as docker, \
                patch.object(monitoring, "archive_runs", return_value=[]), \
                patch.object(monitoring, "prepare_dashboards") as prepare:
            url = monitoring.connect_lab4_live("new-run", "new-id")
        self.assertIn("127.0.0.1:3010/d/mypills-lab4-live", url)
        docker.assert_called_once_with("port", grafana["id"], "3000/tcp")
        prepare.assert_called_once_with([], live_run="new-id")

    def test_lab4_standalone_does_not_start_shared_monitoring(self):
        with patch.object(monitoring, "containers", return_value=[container("new", "lab4", "prometheus")]), \
                patch.object(monitoring, "docker") as docker:
            self.assertIsNone(monitoring.connect_lab4_live("new", "new-id"))
        docker.assert_not_called()

    def test_lab4_live_connection_is_idempotent(self):
        grafana = container("mypills-monitoring", "lab4", "grafana")
        grafana["networks"][monitoring.NETWORK] = {"Aliases": ["grafana"]}
        current = container("new-run", "lab4", "prometheus")
        current["networks"][monitoring.NETWORK] = {"Aliases": ["lab4-prometheus"]}
        with patch.object(monitoring, "containers", return_value=[grafana, current]), \
                patch.object(monitoring, "docker", return_value="127.0.0.1:3000") as docker, \
                patch.object(monitoring, "archive_runs", return_value=[]), \
                patch.object(monitoring, "prepare_dashboards"):
            monitoring.connect_lab4_live("new-run", "new-id")
        docker.assert_called_once_with("port", grafana["id"], "3000/tcp")

    def test_live_monitoring_is_connected_before_preparation_even_if_setup_fails(self):
        events = []
        def prepare(*args):
            events.append("prepare")
            raise ValueError("setup failed")
        stand = {"command": lambda *args: events.append("up"), "prepare_users": prepare}
        def connect(*args):
            events.append("connect")
            return "http://127.0.0.1:3000/d/mypills-lab4-live"
        with patch.object(runner.runpy, "run_path", return_value={"connect_lab4_live": connect}):
            with self.assertRaisesRegex(ValueError, "setup failed"):
                runner.start_and_prepare(stand, {"run": "new", "project": "mypills-lab4-new"}, 2000, "2026-12-17")
        self.assertEqual(events, ["up", "connect", "prepare"])

    def test_monitoring_up_reloads_old_provisioned_source_once(self):
        from io import BytesIO
        response = BytesIO(json.dumps({"url": "http://lab4-prometheus:9090"}).encode())
        with patch.object(monitoring, "urlopen", return_value=response), patch.object(monitoring, "compose") as compose:
            monitoring.ensure_live_datasource(3000)
        self.assertIn("--force-recreate", compose.call_args.args)
        response = BytesIO(json.dumps({"url": "http://live-prometheus:9090"}).encode())
        with patch.object(monitoring, "urlopen", return_value=response), patch.object(monitoring, "compose") as compose:
            monitoring.ensure_live_datasource(3000)
        compose.assert_not_called()

    def test_live_dashboard_ignores_a_previous_run_in_the_page_url(self):
        with tempfile.TemporaryDirectory() as temporary, patch.object(monitoring, "GENERATED", Path(temporary)):
            monitoring.prepare_dashboards([], live_run="new-id")
            dashboard = json.loads((Path(temporary) / "dashboards/lab4-live.json").read_text())
        variables = {v["name"]: v for v in dashboard["templating"]["list"]}
        self.assertEqual(variables["run_id"]["type"], "custom")
        self.assertEqual(variables["run_id"]["current"]["value"], "new-id")
        self.assertTrue(variables["run_id"]["skipUrlSync"])
        self.assertEqual(dashboard["time"], {"from": "now-15m", "to": "now"})

    def test_live_phase_markers_use_k6_origin_and_seconds_to_milliseconds(self):
        plan = {"duration_seconds": 30, "phases": [
            {"name": "linear_rise", "kind": "measure", "start": 0, "end": 30,
             "from_vus": 1000, "target": 2000}]}
        with tempfile.TemporaryDirectory() as temporary, patch.object(monitoring, "ROOT", Path(temporary)):
            path = Path(temporary) / "benchmark-results/lab4/run/run.json"
            path.parent.mkdir(parents=True)
            path.write_text(json.dumps({"plan": plan, "origin": 1797500000, "ended": 1797500040}))
            annotations = monitoring.live_annotations("run")["list"]
        self.assertEqual(len(annotations), 2)
        self.assertIn('+ 30.0) * 1000', annotations[-1]["expr"])
        self.assertIn('run_id="$run_id"', annotations[0]["expr"])
        self.assertTrue(all(a["useValueForTime"] for a in annotations))

    def test_prometheus_sources_are_separated_and_unrelated_services_ignored(self):
        items = [container("run", "lab4", "prometheus"), container("web", "lab5", "prometheus"),
                 container("web", "lab5", "loki"), container("run", "lab4", "db")]
        self.assertEqual(set(monitoring.select_sources(items, {})),
                         {"lab4-prometheus", "lab5-prometheus", "lab5-loki"})
        self.assertEqual(monitoring.select_sources([], {}), {})

    def test_ambiguous_stands_require_explicit_selection(self):
        items = [container("first", "lab4", "prometheus"), container("second", "lab4", "prometheus")]
        with self.assertRaisesRegex(ValueError, "--lab4-project"):
            monitoring.select_sources(items, {})
        selected = monitoring.select_sources(items, {"lab4": "second"})
        self.assertEqual(selected["lab4-prometheus"]["id"], "second-prometheus")
        with self.assertRaisesRegex(ValueError, "нет запущенных"):
            monitoring.select_sources(items, {"lab4": "missing"})

    def test_oneoff_containers_cannot_replace_the_source(self):
        item = container("run", "lab4", "prometheus", **{monitoring.LABEL + "oneoff": "True"})
        self.assertEqual(monitoring.select_sources([item], {}), {})

    def test_reconnect_changes_only_the_dedicated_network(self):
        selected = monitoring.select_sources([container("new", "lab4", "prometheus")], {})
        with patch.object(monitoring, "network_members", return_value={"grafana": {}, "archive": {}, "old": {}}), \
                patch.object(monitoring, "docker") as docker:
            monitoring.connect_sources(selected, {"grafana", "archive"})
        self.assertEqual(docker.call_args_list, [
            unittest.mock.call("network", "disconnect", monitoring.NETWORK, "old"),
            unittest.mock.call("network", "connect", "--alias", "lab4-prometheus", monitoring.NETWORK, "new-prometheus"),
        ])

    def test_repeated_connection_keeps_correct_alias(self):
        item = container("run", "lab4", "prometheus")
        item["networks"][monitoring.NETWORK] = {"Aliases": ["lab4-prometheus"]}
        with patch.object(monitoring, "network_members", return_value={"grafana": {}, item["id"]: {}}), \
                patch.object(monitoring, "docker") as docker:
            monitoring.connect_sources({"lab4-prometheus": item}, {"grafana"})
        docker.assert_not_called()

    def test_archive_import_preserves_sources_and_does_not_reimport_compacted_blocks(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            source = root / "runs/example/prometheus-tsdb/BLOCK"
            source.mkdir(parents=True)
            meta = {"ulid": "BLOCK", "minTime": 1000, "maxTime": 2000}
            (source / "meta.json").write_text(json.dumps(meta))
            runs = monitoring.archive_runs(root / "runs")
            destination = root / "generated/prometheus"
            self.assertEqual(monitoring.prepare_archive(runs, destination), 1)
            self.assertEqual((destination / "BLOCK/meta.json").read_bytes(), (source / "meta.json").read_bytes())
            # Prometheus can compact imported blocks away; the ledger must prevent duplicate samples.
            (destination / "BLOCK/meta.json").unlink()
            (destination / "BLOCK").rmdir()
            self.assertEqual(monitoring.prepare_archive(runs, destination), 0)
            self.assertFalse((destination / "BLOCK").exists())
            self.assertEqual(json.loads((source / "meta.json").read_text()), meta)

    def test_historical_dashboard_uses_absolute_dates_and_archive_by_default(self):
        run = {"run": "archived-run", "from": 1795617848280, "to": 1795618538278, "completed": True}
        with tempfile.TemporaryDirectory() as temporary, patch.object(monitoring, "GENERATED", Path(temporary)):
            monitoring.prepare_dashboards([run])
            dashboard = json.loads((Path(temporary) / "dashboards/lab4.json").read_text())
            self.assertTrue(dashboard["time"]["from"].startswith("2026-11-25T"))
            variables = {v["name"]: v for v in dashboard["templating"]["list"]}
            self.assertEqual(variables["lab4_source"]["current"]["value"], "lab4-archive-prometheus")
            self.assertEqual(variables["run_id"]["current"]["value"], "archived-run")
            home = json.loads((Path(temporary) / "dashboards/home.json").read_text())
            self.assertIn("from=1795617848280&to=1795618538278", home["panels"][-1]["options"]["content"])

    def test_archive_menu_opens_each_run_with_its_own_dates_and_filters(self):
        runs = [
            {"run": "steady-example", "from": 200000, "to": 300000, "completed": True},
            {"run": "ramp-example", "from": 100000, "to": 190000, "completed": True},
            {"run": "check-runner-ramp-01", "from": 50000, "to": 90000, "completed": False},
        ]
        with tempfile.TemporaryDirectory() as temporary, patch.object(monitoring, "GENERATED", Path(temporary)):
            monitoring.prepare_dashboards(runs)
            out = Path(temporary) / "dashboards"
            views = [json.loads(p.read_text()) for p in (out / "runs").glob("*.json")]
            self.assertEqual(len(views), 2)
            self.assertEqual(len({d["uid"] for d in views}), 2)
            self.assertNotIn("check-runner", (out / "home.json").read_text())
            for dashboard in views:
                variables = {v["name"]: v for v in dashboard["templating"]["list"]}
                run = next(r for r in runs if r["run"] == variables["run_id"]["current"]["value"])
                self.assertEqual(variables["run_id"]["type"], "constant")
                self.assertEqual(variables["run_id"]["hide"], 2)
                self.assertEqual(dashboard["time"]["from"], monitoring.datetime.fromtimestamp(
                    run["from"] / 1000, monitoring.timezone.utc).isoformat())
                picker = next(link for link in dashboard["links"] if link.get("asDropdown"))
                self.assertFalse(picker["keepTime"])
                self.assertFalse(picker["includeVars"])
                self.assertEqual(picker["tags"], ["lab4-archive-run"])
                self.assertIn("lab4-archive-run", dashboard["tags"])

    def test_phase_markers_follow_actual_origin_and_stop_at_interruption(self):
        run = {"run": "interrupted", "origin": 1000.125, "ended": 1015.5,
               "status": "interrupted", "plan": {"duration_seconds": 40, "phases": [
                   {"name": "warmup", "kind": "warmup", "start": 0, "end": 10,
                    "from_vus": 1, "target": 1},
                   {"name": "step_2", "kind": "measure", "start": 10, "end": 40,
                    "from_vus": 1, "target": 2},
                   {"name": "future", "kind": "measure", "start": 30, "end": 40,
                    "from_vus": 2, "target": 3},
               ]}}
        events = monitoring.phase_events(run)
        self.assertEqual([e["time"] for e in events], [1000125, 1010125, 1015500])
        self.assertIn("2 VU", events[1]["text"])
        self.assertIn("прерван", events[-1]["text"].lower())
        self.assertFalse(any("future" in e["text"] for e in events))


if __name__ == "__main__":
    unittest.main()

import json
from pathlib import Path
import runpy
import tempfile
import unittest

MONITORING = runpy.run_path(str(Path(__file__).resolve().parents[2] / 'monitoring.py'))


class Lab6ComparisonTest(unittest.TestCase):
    def test_short_phase_cpu_uses_counter_delta(self):
        import sys
        sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
        try:
            from lab4lib.analysis import resources_window
            prom = {'rate_window_seconds': 4, 'series': {'raw_resources': [{
                'metric': {'__name__': 'container_cpu_usage_seconds_total',
                           'container_label_com_docker_compose_service': 'app'},
                'values': [[100, '4'], [102, '4.4'], [104, '4.8']]}]}}
            cpu = resources_window(prom, 100, 0, 5)['app']['cpu_percent']['mean']
            self.assertAlmostEqual(cpu, 20)
        finally:
            sys.path.pop(0)

    def test_remaining_schedule_covers_four_profiles_within_load_budget(self):
        import sys
        sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
        try:
            from lab4lib.profiles import remaining_plan
            plan = remaining_plan(64, 256, [16, 64, 128])
        finally:
            sys.path.pop(0)
        names = {p['name'] for p in plan['phases']}
        self.assertTrue({'steady-errors10', 'steady-errors20', 'ramp-step-64', 'stress-overload'} <= names)
        self.assertLess(15 * (plan['duration_seconds'] + plan['grace_seconds']), 2400)

    def test_overview_has_one_group_per_profile_and_weights_phases(self):
        with tempfile.TemporaryDirectory() as directory:
            runs = []
            for profile in ('steady', 'steady-errors10', 'steady-errors20', 'ramp', 'stress'):
                for mode, tracing, level, value in (('base', 'off', 'info', 10),
                        ('trace', 'on', 'info', 20), ('debug', 'off', 'debug', 30)):
                    path = Path(directory) / (profile + mode)
                    path.mkdir()
                    phases = [{'name': name, 'kind': 'measure', 'start': start, 'end': end,
                               'resources': {'app': {'cpu_percent': {'mean': value + extra}}}}
                              for name, start, end, extra in [('a', 0, 10, 0), ('b', 10, 40, 4)]]
                    (path / 'summary.json').write_text(json.dumps({'phases': phases}))
                    runs.append({'profile': profile, 'status': 'completed', 'tracing': tracing,
                                 'log_level': level, 'path': path / 'prometheus-tsdb'})
            chart = MONITORING['lab6_overview_chart'](runs, 'app', 'cpu_percent', 1, 0)
            sql = chart['targets'][0]['rawSql']
            self.assertIn("('Steady', 13, 23, 33)", sql)
            self.assertIn("('Ramp', 13, 23, 33)", sql)
            self.assertIn("('Stress', 13, 23, 33)", sql)

    def test_repeat_charts_average_complete_matching_cycles(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            runs = []
            for cycle in (1, 2, 3):
                for mode, tracing, level, offset in (('base', 'off', 'info', 0),
                        ('trace', 'on', 'info', 2), ('debug', 'off', 'debug', 4)):
                    if cycle == 3 and mode == 'debug':
                        continue
                    name = f'{cycle}-{mode}'
                    path = root / name
                    path.mkdir()
                    (path / 'summary.json').write_text(json.dumps({'phases': [{
                        'kind': 'measure', 'name': 'measure', 'target': 64,
                        'resources': {'app': {'cpu_percent': {'mean': cycle * 10 + offset},
                                              'ram_bytes': {'mean': 10485760}}}}]}))
                    runs.append({'run': name, 'path': path / 'prometheus-tsdb', 'batch': 'batch',
                        'cycle': cycle, 'status': 'completed', 'origin': 10, 'profile': 'steady',
                        'tracing': tracing, 'log_level': level, 'comparison': {'images': {'app': 'same'}},
                        'from': 1, 'to': cycle * 100})
            chart = MONITORING['lab6_bar_chart'](runs, 'app', 'cpu_percent', 1, 0, 0)
            self.assertIn('15, 17, 19', chart['targets'][0]['rawSql'])
            table = MONITORING['lab6_comparison'](runs)
            self.assertIn('15.00 (10.00–20.00)', table)
            self.assertNotIn('[3](', table)

    def test_short_repeat_schedule_fits_budget_and_rotates_order(self):
        runner = runpy.run_path(str(Path(__file__).resolve().parents[2] / 'testing-lab6-repeat.py'))
        orders = runner['ORDERS']
        self.assertEqual(len(orders), 5)
        self.assertTrue(all(set(order) == {'base', 'trace', 'debug'} for order in orders))
        self.assertEqual({order[0] for order in orders}, {'base', 'trace', 'debug'})
        self.assertLessEqual(len(orders) * 3 * (runner['MEASURE'] + runner['WARMUP'] + runner['GRACE']), 1800)

    def test_trace_page_does_not_depend_on_explore_permissions(self):
        traces, detail, comparison = MONITORING['lab6_pages']([])
        table = next(panel for panel in traces['panels'] if panel['type'] == 'table')
        link = table['fieldConfig']['overrides'][0]['properties'][0]['value'][0]['url']
        self.assertIn('/d/mypills-testing-lab6-trace-detail', link)
        self.assertEqual('traces', detail['panels'][0]['type'])
        self.assertEqual('traceql', detail['panels'][0]['targets'][0]['queryType'])
        self.assertEqual('mypills-testing-lab6-comparison', comparison['uid'])
        self.assertEqual(8, sum(panel['type'] == 'barchart' for panel in comparison['panels']))

    def test_only_same_series_and_matching_environment_are_compared(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            runs = []
            for name, series, trace, cpu in [('base', 'one', 'off', 10), ('trace', 'one', 'on', 15),
                                              ('other', 'two', 'on', 30)]:
                path = root / name
                path.mkdir()
                (path / 'summary.json').write_text(json.dumps({'quality': {'issues': []}, 'phases': [{
                    'kind': 'measure', 'name': 'steady', 'target': 8,
                    'resources': {'app': {'cpu_percent': {'mean': cpu}, 'ram_bytes': {'mean': 10485760}}}}]}))
                runs.append({'run': name, 'path': path / 'prometheus-tsdb', 'series': series,
                             'status': 'completed', 'origin': 10, 'profile': 'steady', 'tracing': trace,
                             'log_level': 'info', 'comparison': {'images': {'app': 'same'}}, 'from': 1, 'to': 2})
            table = MONITORING['lab6_comparison'](runs)
            self.assertIn('+50.0%', table)
            other_row = next(row for row in table.splitlines() if row.startswith('| two |'))
            self.assertIn('| — |', other_row)

            chart = MONITORING['lab6_bar_chart'](runs, 'app', 'cpu_percent', 1, 0, 0)
            self.assertNotIn('15', chart['targets'][0]['rawSql'])  # No debug run: no complete group.

    def test_labels_distinguish_logging_and_tracing(self):
        label = MONITORING['lab6_label']
        self.assertIn('с трассировкой', label({'profile': 'steady', 'tracing': 'on', 'log_level': 'info', 'origin': 10, 'series': 'x'}))
        self.assertIn('расширенным логированием', label({'profile': 'steady', 'tracing': 'off', 'log_level': 'debug', 'origin': 10, 'series': 'x'}))
        self.assertIn('Пробный', label({'profile': 'ramp-linear', 'tracing': 'on', 'log_level': 'debug', 'origin': 10}))


if __name__ == '__main__':
    unittest.main()

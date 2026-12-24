import copy
import json
import math
from pathlib import Path
import sys
import tempfile
import unittest

sys.path.insert(0,str(Path(__file__).resolve().parents[2]))
from lab4lib.analysis import counter_delta, histogram_quantiles, rate_bins, read_samples, recovery, sql_rates, stats, window
from lab4lib.profiles import plan, phase_at
from lab4lib.report import fingerprint, levels_from, pairs


def request(time, ms=10, start=None, outcome='success', intentional=False):
    return {'time':time,'start':time-.01 if start is None else start,'ms':ms,
            'operation':'list_items','outcome':outcome,'intentional':intentional,'business':True}


class AnalysisTest(unittest.TestCase):
    def test_short_linear_ramp_has_exact_duration_and_no_extra_phases(self):
        value=plan('ramp-linear',start_vus=1000,end_vus=2000,duration=30)
        self.assertEqual(value['duration_seconds'],30)
        self.assertEqual(value['start_vus'],1000)
        self.assertEqual(value['max_vus'],2000)
        self.assertEqual(value['grace_seconds'],0)
        self.assertEqual(len(value['phases']),1)
        phase=value['phases'][0]
        self.assertEqual((phase['start'],phase['end'],phase['from_vus'],phase['target'],phase['kind']),
                         (0,30,1000,2000,'measure'))

    def test_linear_ramp_rejects_invalid_bounds_and_mixed_profile_options(self):
        for args in ({'start_vus':0}, {'end_vus':2001}, {'start_vus':20,'end_vus':10},
                     {'duration':0}, {'normal':1}, {'validation':True}, {'steps':[1,2]}):
            with self.subTest(args=args),self.assertRaises(ValueError):
                plan('ramp-linear',**args)

    def test_real_profiles_and_boundaries(self):
        ramp=plan('ramp')
        self.assertEqual(ramp['duration_seconds'],510)
        self.assertEqual([p['target'] for p in ramp['phases'] if p['kind']=='measure'],[1,4,8,16,32,64,128])
        self.assertEqual(phase_at(ramp,30)['name'],'step_1')
        self.assertIsNone(phase_at(ramp,510))
        self.assertEqual(plan('stress',normal=4,stress=16)['duration_seconds'],390)
        self.assertEqual(plan('steady-errors20',normal=4)['error_percent'],20)
        self.assertEqual(plan('steady',normal=4)['duration_seconds'],630)

    def test_short_steady_has_fixed_measurement_and_grace(self):
        value = plan('steady', normal=64, measure_seconds=70, warmup_seconds=20, grace_seconds=20)
        self.assertEqual(value['duration_seconds'], 90)
        self.assertEqual(value['grace_seconds'], 20)
        self.assertEqual([(p['kind'], p['seconds'], p['target']) for p in value['phases']],
                         [('warmup', 20, 64), ('measure', 70, 64)])
        with self.assertRaises(ValueError):
            plan('steady', normal=64, measure_seconds=70)
        stress = plan('stress', normal=64, stress=256, measure_seconds=180, warmup_seconds=60, grace_seconds=60)
        self.assertEqual(stress['duration_seconds'], 240)
        self.assertEqual(sum(p['seconds'] for p in stress['phases'][1:]), 180)

    def test_memory_gauges_cover_whole_measurement_phase(self):
        from lab4lib.analysis import resources_window
        def series(value):
            return [{'metric': {'container_label_com_docker_compose_service': 'app'}, 'values': [[101, str(value)], [115, str(value + 2)]]}]
        prom = {'series': {'rss_bytes': series(10), 'cache_bytes': series(20)}, 'rate_window_seconds': 10}
        resources = resources_window(prom, 100, 0, 20)['app']
        self.assertEqual(resources['rss_bytes']['mean'], 11)
        self.assertEqual(resources['cache_bytes']['mean'], 21)

    def test_profile_rejects_invalid_or_large_validation(self):
        for args in ({'profile':'no'}, {'profile':'ramp','repeat':3},
                     {'profile':'ramp','steps':[4,1]}, {'profile':'stress'},
                     {'profile':'stress','normal':4,'stress':4},
                     {'profile':'ramp','validation':True,'steps':[128]}):
            with self.subTest(args=args),self.assertRaises(ValueError):
                plan(**args)
        self.assertEqual(plan('ramp',validation=True)['max_vus'],2)

    def test_nearest_rank_not_mean_of_window_percentiles(self):
        values=[1]*99+[1000]
        self.assertEqual(stats(values)['p99'],1)
        self.assertEqual(stats(values)['max'],1000)
        self.assertIsNone(stats([])['p95'])
        self.assertEqual(stats([1,2,3,4])['median'],2.5)
        self.assertEqual(stats([1,2,3,4])['p50'],2)

    def test_rate_zero_windows_and_partial_tail(self):
        bins=rate_bins([request(1),request(22)],0,25)
        self.assertEqual([b['rps'] for b in bins],[.1,0,.2])
        self.assertTrue(bins[-1]['partial'])
        self.assertEqual(window([request(1),request(22)],0,25)['rps']['rps']['mean'],.05)

    def test_cross_boundary_and_injected_errors(self):
        rows=[request(11,ms=2000,start=9),request(12,ms=20),
              request(13,ms=2,outcome='expected_error',intentional=True)]
        result=window(rows,10,20)
        self.assertEqual(result['requests'],3)
        self.assertEqual(result['latency_ms']['p95'],20)
        self.assertEqual(result['cross_boundary_requests'],1)
        self.assertEqual(result['unexpected_error_rate'],0)
        self.assertAlmostEqual(result['actual_error_percent'],100/3)

    def test_counter_reset_and_empty_histogram_serializable(self):
        self.assertEqual(counter_delta([(0,10),(2,15),(4,2),(6,7)],1,6),12)
        self.assertEqual(counter_delta([(2,15)],0,1),0)
        empty=histogram_quantiles([(1,0),(math.inf,0)])
        self.assertIsNone(empty['p99'])
        json.dumps(empty,allow_nan=False)
        result=histogram_quantiles([(1,50),(2,100),(math.inf,100)])
        self.assertEqual(result['p50'],1)
        self.assertAlmostEqual(result['p95'],1.9)
        self.assertEqual(histogram_quantiles([(1,100),(math.inf,50)])['invalid'],'non_monotonic_buckets')

    def test_recovery_requires_three_full_windows_at_normal_vus(self):
        rows=[request(t+.5) for t in range(60)]
        vus=[(t,2 if t<10 else 1) for t in range(60)]
        result=recovery(rows,0,60,vus,1)
        self.assertEqual(result['seconds'],40)
        self.assertFalse(recovery(rows,0,29,vus,1)['observed'])
        self.assertFalse(recovery([],0,60,vus,1)['observed'])

    def test_pair_requires_two_comparable_real_runs(self):
        comparison={'plan':plan('ramp'),'source':{'file':'hash'}}
        meta={'profile':'ramp','repeat':1,'run':'one','comparison':comparison,'created_utc':'2026-11-24','validation_only':False}
        summary={'eligible_for_capacity':True}
        other=copy.deepcopy(meta)
        other.update(repeat=2,run='two')
        other['comparison']['plan']['repeat']=2
        self.assertEqual(fingerprint(comparison),fingerprint(other['comparison']))
        self.assertFalse(pairs([(meta,summary)]))
        self.assertIn('ramp',pairs([(meta,summary),(other,summary)]))
        other['comparison']['source']['file']='changed'
        self.assertFalse(pairs([(meta,summary),(other,summary)]))

    def test_levels_need_actual_failed_step(self):
        meta={'run':'one','comparison':{'plan':{},'source':{}}}
        summary={'phases':[{'target':n,'evaluation':{'stable':good}} for n,good in [(1,True),(4,True),(8,False)]]}
        levels,_=levels_from([(meta,summary),(meta,summary)])
        self.assertEqual((levels['stable'],levels['normal'],levels['stress']),(4,2,8))
        summary['phases'][-1]['evaluation']['stable']=True
        self.assertIsNone(levels_from([(meta,summary),(meta,summary)])[0])

    def test_raw_request_metadata_and_interrupted_session(self):
        def point(name,value,tags=None,metadata=None):
            return {'type':'Point','metric':name,'data':{'time':'2026-01-01T00:00:01Z',
                'value':value,'tags':tags or {},'metadata':metadata or {}}}
        from datetime import datetime,timezone
        origin=datetime(2026,1,1,tzinfo=timezone.utc).timestamp()
        rows=[point('lab4_sessions_started',1,{'kind':'browse'}),
              point('lab4_http_ms',50,{'operation':'login','outcome':'success','business':'false'},
                    {'request_started_unix':str(origin+.9)})]
        with tempfile.TemporaryDirectory() as tmp:
            path=Path(tmp)/'raw.jsonl'
            path.write_text('\n'.join(json.dumps(r) for r in rows)+'\n')
            data=read_samples(path,origin)
        self.assertEqual(data['interrupted'],1)
        self.assertEqual(data['missing_start'],0)
        self.assertAlmostEqual(data['http'][0]['start'],.9,places=5)

    def test_sql_rate_zero_interval_is_retained(self):
        prom={'series':{'sql_count':[{'metric':{'mode':'read','outcome':'success'},
              'values':[[0,'10'],[10,'30'],[20,'30']]}]}}
        result=sql_rates(prom,0,0,20)
        self.assertEqual([b['read_success'] for b in result['bins']],[2,0])
        self.assertEqual(result['stats']['read_success']['mean'],1)


if __name__=='__main__':
    unittest.main()

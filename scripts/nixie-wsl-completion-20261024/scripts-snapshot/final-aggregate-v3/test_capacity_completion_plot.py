import copy
import unittest
from plot_capacity_completion import payload,planned_items


class PlotDataTests(unittest.TestCase):
    def fixture(self,mixed=False,phase_status='PASS',source_status='PASS'):
        policy='native-admission';phase='mixed-native' if mixed else 'native'
        order=[dict(policy=policy,width=8192,seed=s,arrival='uniform') for s in ((20,20,20) if mixed else (41,43,45))]
        group=dict(name='cohort',monitor_cohort='PERSISTENT_NVML_V2',phase=phase,planned_order=order,
                   cohort_status=phase_status,performance_summary_allowed=phase_status=='PASS',planned_attempts=3,
                   requested_attempts=3,unexecuted_plan_count=0,entries=[],configuration_cells=[])
        rows=[]
        for i,s in enumerate((20,20,20) if mixed else (41,43,45)):
            row=dict(run_id='r'+str(i),width=8192,seed=s,policy=policy,arrival_pattern='uniform',requests=24,interval_ms=1000,
                worker_sha256='w',llm_worker_sha256='l' if mixed else None,monitor_identity={'cohort':'PERSISTENT_NVML_V2'},
                monitor_identity_sha256='m',build_identity_sha256='b',steps=32 if mixed else 64,batch=128,jobs=2)
            rows.append(row)
            group['entries'].append(dict(run_id=row['run_id'],source_status=source_status,eligible=source_status=='PASS' and phase_status=='PASS',
                application_makespan_s=[10,30,20][i],foreground={'latency_ms':{m:{'p95':float(i+1)} for m in ('ttft_ms','tpot_ms','queue_ms')}}))
        group['configuration_cells']=[dict(configuration={'fixture_configuration':'same'},run_ids=[r['run_id'] for r in rows])]
        return {'groups':[copy.deepcopy(group)]},{'groups':[group],'runs':rows}
    def test_all_three_points_and_median_without_tail_pooling(self):
        d,a=self.fixture(mixed=True);value=payload(d,a);cell=value['cells'][0]
        self.assertEqual([p['makespan_s'] for p in cell['points']],[10,30,20]);self.assertEqual(cell['medians']['makespan_s'],20)
        self.assertEqual(cell['medians']['ttft_ms'],2);self.assertEqual(cell['planned'],3)
        self.assertEqual([p['requests'] for p in cell['points']],[24,24,24])
        self.assertIn('not a fully held-out',value['mixed_scope'])
    def test_failed_phase_passes_remain_censored_even_if_entry_claims_eligible(self):
        d,a=self.fixture(phase_status='FAIL')
        for e in a['groups'][0]['entries']:e['eligible']=True
        value=payload(d,a);cell=value['cells'][0]
        self.assertEqual(cell['points'],[]);self.assertEqual(cell['censored_pass'],3);self.assertEqual(cell['status_counts'],{'PASS':3})
    def test_safety_refusal_has_no_latency_point(self):
        d,a=self.fixture(source_status='NOT_RUN_SAFETY');value=payload(d,a);cell=value['cells'][0]
        self.assertEqual(cell['eligible'],0);self.assertEqual(cell['status_counts'],{'NOT_RUN_SAFETY':3})
        self.assertEqual(cell['medians'],{});self.assertEqual(value['blocked_width'],12288)
    def test_changed_monitor_build_or_worker_cannot_pool(self):
        for key in ('monitor_identity_sha256','build_identity_sha256','worker_sha256'):
            d,a=self.fixture();a['runs'][1][key]='changed'
            with self.assertRaises(ValueError):payload(d,a)
    def test_invalid_or_missing_metric_is_not_silently_dropped(self):
        d,a=self.fixture();a['groups'][0]['entries'][0]['application_makespan_s']=None
        with self.assertRaises(ValueError):payload(d,a)
        d,a=self.fixture(mixed=True);a['groups'][0]['entries'][0]['foreground']['latency_ms']['queue_ms']['p95']=float('nan')
        with self.assertRaises(ValueError):payload(d,a)
    def test_not_started_phase_retains_declared_denominators(self):
        p=dict(name='pending',phase='nixie',cohort_status='NOT_STARTED',performance_summary_allowed=False,
            monitor_cohort='PERSISTENT_NVML_V2',planned_attempts=12,requested_attempts=0,requested_widths=[8192,10240],entries=[])
        self.assertEqual(len(planned_items(p)),12)
        value=payload({'groups':[p]},{'groups':[p],'runs':[]})
        self.assertEqual(sum(c['unexecuted'] for c in value['cells']),12)
        self.assertTrue(all(c['planned']==3 and c['eligible']==0 for c in value['cells']))

    def test_aggregate_configuration_split_cannot_be_merged_by_plot(self):
        d,a=self.fixture(mixed=True)
        a['groups'][0]['configuration_cells']=[dict(configuration={'arrival_trace_sha256':'a'},run_ids=['r0']),
            dict(configuration={'arrival_trace_sha256':'b'},run_ids=['r1','r2'])]
        with self.assertRaises(ValueError):payload(d,a)

    def test_plot_labels_reject_changed_steps_jobs_interval_or_seed(self):
        for mixed,key,value in [(False,'steps',32),(False,'jobs',1),(True,'interval_ms',4000),(True,'seed',41)]:
            d,a=self.fixture(mixed=mixed);a['runs'][0][key]=value
            with self.assertRaises(ValueError):payload(d,a)

    def test_plot_refuses_unresolved_design_aggregate_or_phase_errors(self):
        for location in ('design','aggregate','phase'):
            d,a=self.fixture()
            target=d if location=='design' else a if location=='aggregate' else a['groups'][0]
            target['errors']=['frozen receipt mismatch']
            with self.assertRaises(ValueError):payload(d,a)


if __name__=='__main__':unittest.main()

import json
from pathlib import Path
import tempfile
import unittest
import assemble_final_capacity_design as design
from aggregate_capacity import inventory,assemble


class FinalDesignTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory();self.root=Path(self.temp.name)
    def tearDown(self):self.temp.cleanup()
    def put(self,path,value):
        p=self.root/path;p.parent.mkdir(parents=True,exist_ok=True);p.write_text(json.dumps(value));return p
    def run_row(self,name='a',status='PASS',report='chosen-validation.json',cohort='PERSISTENT_NVML_V2'):
        directory=self.root/'capacity-runs'/name
        meta=dict(width=8192,seed=41,steps=64,batch=128,backend='native',policy='native-admission',jobs=2)
        self.put(str(directory.relative_to(self.root))+'/metadata.json',meta)
        self.put(str(directory.relative_to(self.root))+'/results.json',dict(status=status))
        self.put(str(directory.relative_to(self.root))+'/'+report,dict(status=status,workload=dict(application_makespan_s=2)))
        ident=dict(cohort=cohort,helper_sha256='a'*64)
        self.put(str(directory.relative_to(self.root))+'/monitor-identity.json',ident)
        return dict(path=str(directory),width=8192,seed=41,policy='native-admission',backend='native',status=status,
                    validation_status=status,validation_filename=report,monitor_identity=ident)
    def phase(self,row,status='PASS',planned=1):
        directory=self.root/'direct-monitor-cohorts'/'example-native'
        order=[{k:row[k] for k in ('width','seed','policy','backend')} for _ in range(planned)]
        self.put('direct-monitor-cohorts/example-native/design.json',dict(phase='native',cohort='PERSISTENT_NVML_V2',
            order=order,monitor_identity=row['monitor_identity'],requested_widths=[8192,10240]))
        self.put('direct-monitor-cohorts/example-native/summary.json',[row])
        self.put('direct-monitor-cohorts/example-native/completion.json',dict(status=status,planned=planned,attempted=1))
        return directory
    def test_failed_phase_keeps_partial_pass_but_no_timing_summary(self):
        row=self.run_row();cohort=design.phase_group(self.root,self.phase(row,'FAIL',2))
        self.assertEqual(cohort['planned_attempts'],2);self.assertEqual(cohort['unexecuted_plan_count'],1)
        self.assertEqual(cohort['runs'][0]['source_status'],'PASS');self.assertFalse(cohort['performance_summary_allowed'])
        report=assemble(inventory(self.root),dict(groups=[cohort]))['groups'][0]
        self.assertEqual(report['eligible_completed_runs'],0);self.assertEqual(report['source_status_counts'],{'PASS':1})
        self.assertEqual(report['configuration_cells'],[])
        self.assertTrue(report['entries'][0]['source_and_selected_report_pass'])
    def test_missing_completion_cannot_adopt_successful_summary(self):
        row=self.run_row();directory=self.phase(row);(directory/'completion.json').unlink()
        cohort=design.phase_group(self.root,directory)
        self.assertEqual(cohort['cohort_status'],'INCOMPLETE');self.assertFalse(cohort['performance_summary_allowed'])
    def test_explicit_correction_is_selected_without_erasing_original_fail(self):
        row=self.run_row(report='independent-capacity-validation-v2.json')
        self.put('capacity-runs/a/independent-capacity-validation.json',dict(status='FAIL'))
        row['original_validation_status']='FAIL';row['correction_filename']='correction.json'
        row['validation_sha256']=design.sha(self.root/'capacity-runs/a/independent-capacity-validation-v2.json')
        cohort=design.group(self.root,'tuning','tuning',[row],1,'independent-capacity-validation.json')
        self.assertTrue(cohort['performance_summary_allowed']);self.assertEqual(cohort['runs'][0]['original_validation_status'],'FAIL')
        self.assertEqual(json.loads((self.root/'capacity-runs/a/independent-capacity-validation.json').read_text())['status'],'FAIL')
    def test_summary_reordering_or_changed_metadata_blocks_performance(self):
        row=self.run_row();directory=self.phase(row)
        meta=json.loads((self.root/'capacity-runs/a/metadata.json').read_text());meta['width']=10240
        self.put('capacity-runs/a/metadata.json',meta)
        cohort=design.phase_group(self.root,directory)
        self.assertFalse(cohort['performance_summary_allowed']);self.assertTrue(any('metadata width' in x for x in cohort['errors']))
        row['seed']=43;self.put('direct-monitor-cohorts/example-native/summary.json',[row])
        cohort=design.phase_group(self.root,directory)
        self.assertTrue(any('predeclared order' in x for x in cohort['errors']))
    def test_report_hash_and_monitor_mismatch_never_use_another_pass(self):
        row=self.run_row();row['validation_sha256']='f'*64;directory=self.phase(row)
        cohort=design.phase_group(self.root,directory)
        self.assertFalse(cohort['performance_summary_allowed']);self.assertTrue(any('hash' in x for x in cohort['errors']))
        row.pop('validation_sha256');row['monitor_identity']['helper_sha256']='b'*64
        self.put('direct-monitor-cohorts/example-native/summary.json',[row])
        cohort=design.phase_group(self.root,directory)
        self.assertFalse(cohort['performance_summary_allowed']);self.assertTrue(any('monitor' in x for x in cohort['errors']))
    def test_duplicate_run_or_unmatched_completed_count_is_not_more_trials(self):
        row=self.run_row();cohort=design.group(self.root,'bad','formal',[row,row],2,'chosen-validation.json')
        self.assertFalse(cohort['performance_summary_allowed']);self.assertEqual(len(cohort['runs']),2)
        cohort=design.group(self.root,'bad','formal',[row],2,'chosen-validation.json',completion=dict(status='PASS',attempted=2,planned=2))
        self.assertFalse(cohort['performance_summary_allowed']);self.assertEqual(cohort['unexecuted_plan_count'],1)
    def test_probe_never_becomes_formal_timing_and_refusal_remains_refusal(self):
        row=self.run_row(status='NOT_RUN_SAFETY');directory=self.phase(row)
        value=design.read(directory/'design.json');value['phase']='pilot';self.put('direct-monitor-cohorts/example-native/design.json',value)
        cohort=design.phase_group(self.root,directory)
        self.assertEqual(cohort['role'],'probe');self.assertFalse(cohort['performance_summary_allowed'])
        self.assertEqual(cohort['runs'][0]['source_status'],'NOT_RUN_SAFETY')
    def test_wrapper_refusal_without_run_directory_keeps_control_record(self):
        row=dict(status='NOT_RUN_SAFETY',policy='hybrid',control_path='/a/stage3',wrapper_preflight={'launched_jobs':0})
        cohort=design.group(self.root,'three','feasibility',[row],3,'chosen-validation.json',
            completion=dict(status='NOT_RUN_SAFETY',planned=3,attempted=1),allow_performance=False)
        self.assertEqual(len(cohort['control_only_rows']),1);self.assertEqual(cohort['unexecuted_plan_count'],2)
        self.assertFalse(cohort['performance_summary_allowed'])

    def test_not_started_reduced_scope_remains_planned_without_fabricated_trials(self):
        value=design.assemble(self.root)
        phases=[g for g in value['groups'] if g.get('cohort_status')=='NOT_STARTED']
        self.assertEqual({g['phase'] for g in phases},set(design.SUPPORTED_V2_PHASES))
        self.assertEqual(sum(g['planned_attempts'] for g in phases),72)
        self.assertEqual({g['comparison_set'] for g in phases},set(design.EXPECTED_COMPARISONS))
        self.assertTrue(all(g['attempted_summary_rows']==0 and g['unexecuted_plan_count']==12 and not g['runs'] for g in phases))
        self.assertTrue(all(not g['performance_summary_allowed'] for g in phases))
        self.assertEqual(next(g for g in value['groups'] if g['role']=='feasibility')['cohort_status'],'BLOCKED_MONITOR_PRECONDITION')

    def test_window_pilot_uses_mixed_report_but_is_never_performance(self):
        row=self.run_row(report='independent-mixed-validation.json');directory=self.phase(row)
        value=design.read(directory/'design.json');value.update(phase='mixed-window-pilot',comparison_set='MIXED_WINDOW48_V1',requests=48,allow_performance=False)
        self.put('direct-monitor-cohorts/example-native/design.json',value)
        cohort=design.phase_group(self.root,directory)
        self.assertEqual(cohort['role'],'probe');self.assertFalse(cohort['performance_summary_allowed'])
        self.assertEqual(cohort['requests'],48);self.assertEqual(cohort['comparison_set'],'MIXED_WINDOW48_V1')

    def test_window_hash_status_and_post_design_drift_are_rejected(self):
        row=self.run_row(report='independent-mixed-validation.json');row['policy']='hybrid'
        meta=design.read(self.root/'capacity-runs/a/metadata.json');meta['policy']='hybrid'
        self.put('capacity-runs/a/metadata.json',meta)
        path=self.put('capacity-runs/a/active-request-state-window.json',dict(status='PASS',overlapping_request_ids=[1]))
        row.update(active_window_status='PASS',active_window_sha256=design.sha(path))
        cohort=design.group(self.root,'window','mixed',[row],1,'independent-mixed-validation.json',active_window_required=True)
        self.assertTrue(cohort['performance_summary_allowed'])
        self.put('capacity-runs/a/active-request-state-window.json',dict(status='INCONCLUSIVE'))
        report=assemble(inventory(self.root),dict(groups=[cohort]))
        self.assertEqual(report['groups'][0]['eligible_completed_runs'],0)
        self.assertTrue(any('active-window bytes' in x for x in report['errors']))
        cohort=design.group(self.root,'window','mixed',[row],1,'independent-mixed-validation.json',active_window_required=True)
        self.assertFalse(cohort['performance_summary_allowed']);self.assertTrue(any('active-window status' in x for x in cohort['errors']))

    def test_failed_window_pilot_preserves_twenty_four_blocked_prospective_points(self):
        row=self.run_row(report='independent-mixed-validation.json');directory=self.phase(row,'FAIL')
        value=design.read(directory/'design.json');value.update(phase='mixed-window-pilot',comparison_set='MIXED_WINDOW48_V1',requests=48,
            allow_performance=False,all_prospective_phase_orders={p:[dict(policy='hybrid',requests=48) for _ in range(12)] for p in ('mixed-native','mixed-nixie')})
        self.put('direct-monitor-cohorts/example-native/design.json',value)
        result=design.assemble(self.root)
        blocked=[g for g in result['groups'] if g.get('cohort_status')=='BLOCKED_WINDOW_PRECONDITION']
        self.assertEqual(len(blocked),2);self.assertEqual(sum(g['planned_attempts'] for g in blocked),24)
        self.assertTrue(all(g['attempted_summary_rows']==0 and len(g['planned_order'])==12 and g['sources'] for g in blocked))

    def test_diagnostic_cannot_enable_performance_by_omission_or_true(self):
        row=self.run_row(report='independent-mixed-validation.json');directory=self.phase(row)
        value=design.read(directory/'design.json');value['phase']='mixed-priority-diagnostic'
        for flag in (None,True):
            if flag is not None:value['allow_performance']=flag
            self.put('direct-monitor-cohorts/example-native/design.json',value)
            cohort=design.phase_group(self.root,directory)
            self.assertEqual(cohort['role'],'probe');self.assertFalse(cohort['performance_summary_allowed'])
            cohort['performance_summary_allowed']=True
            report=assemble(inventory(self.root),dict(groups=[cohort]))
            self.assertEqual(report['groups'][0]['eligible_completed_runs'],0)
            self.assertFalse(report['groups'][0]['performance_summary_allowed'])


if __name__=='__main__':unittest.main()

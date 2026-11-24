"""CPU-only adversarial tests for terminal OS-death evidence exceptions."""
import copy,json,tempfile,unittest
from pathlib import Path
from validate_cublas_completion import assess_exit_exceptions,validate_with_completion_exceptions
from test_cublas_trace_validator import fixture as call_fixture


def fixture():
    records=call_fixture()+[
        dict(event='complete',kind='llm',pid=101,monotonic_ns=30,success=True),
        dict(event_type='quiesce_begin',source='sidecar',pid=101,sequence=2,monotonic_ns=40,in_flight=0,sync_success=False),
        dict(event_type='quiesce_end',source='sidecar',pid=101,sequence=2,monotonic_ns=41,in_flight=0,sync_success=False)]
    for n,r in enumerate(records,1):r['_origin']=f'llm.log:{n}'
    daemon=[dict(event_type='hybrid_stop_start',epoch=7,monotonic_ns=38,target_pids=[101],active_pids=[]),
            dict(event_type='hybrid_active_set',reason='all_live_stopped',epoch=8,monotonic_ns=50,
                 active_pids=[],target_pids=[101],acknowledged_pids=[101],os_confirmed_dead_pids=[101],all_quiesced=True)]
    return records,daemon,{101:0}


class CompletionExceptionTests(unittest.TestCase):
    def check(self,records,daemon,codes):
        original=copy.deepcopy((records,daemon,codes));r=assess_exit_exceptions(records,daemon,codes)
        self.assertEqual((records,daemon,codes),original);return r

    def test_exact_terminal_exit_passes_without_claiming_sync_success(self):
        r=self.check(*fixture());self.assertEqual(r['status'],'PASS',r)
        self.assertFalse(r['exceptions'][0]['sync_success'])

    def test_failure_during_work_not_exempt(self):
        rows,daemon,codes=fixture()
        next(r for r in rows if r.get('event')=='complete')['monotonic_ns']=42
        self.assertEqual(self.check(rows,daemon,codes)['status'],'FAIL')

    def test_nonzero_exit_not_exempt(self):
        rows,daemon,codes=fixture();codes[101]=1
        self.assertEqual(self.check(rows,daemon,codes)['status'],'FAIL')

    def test_no_actual_death_ack_not_exempt(self):
        rows,daemon,codes=fixture();daemon[-1]['os_confirmed_dead_pids']=[]
        self.assertEqual(self.check(rows,daemon,codes)['status'],'FAIL')

    def test_death_ack_before_failure_not_exempt(self):
        rows,daemon,codes=fixture();daemon[-1]['monotonic_ns']=39
        self.assertEqual(self.check(rows,daemon,codes)['status'],'FAIL')

    def test_post_failure_cublas_submission_not_exempt(self):
        rows,daemon,codes=fixture();rows.append(dict(rows[0],monotonic_ns=42,call_id=2))
        self.assertEqual(self.check(rows,daemon,codes)['status'],'FAIL')

    def test_post_failure_enable_not_exempt(self):
        rows,daemon,codes=fixture();daemon.append(dict(event_type='hybrid_active_set',reason='enable',monotonic_ns=51,enabled_pid=101,active_pids=[101]))
        self.assertEqual(self.check(rows,daemon,codes)['status'],'FAIL')

    def test_post_failure_dma_not_exempt(self):
        rows,daemon,codes=fixture();daemon.append(dict(event_type='migration_start',pid=101,monotonic_ns=51))
        self.assertEqual(self.check(rows,daemon,codes)['status'],'FAIL')

    def test_nonzero_lease_not_exempt(self):
        rows,daemon,codes=fixture();rows[-2]['in_flight']=1
        self.assertEqual(self.check(rows,daemon,codes)['status'],'FAIL')

    def test_repeated_failure_not_exempt(self):
        rows,daemon,codes=fixture();rows.append(dict(rows[-1],sequence=3,monotonic_ns=42))
        self.assertEqual(self.check(rows,daemon,codes)['status'],'FAIL')

    def test_unrelated_strict_failure_is_retained_and_files_unchanged(self):
        rows,daemon,codes=fixture()
        with tempfile.TemporaryDirectory() as name:
            folder=Path(name)
            for row in rows:row.pop('_origin')
            # Deliberately break forward provenance: the terminal-exit proof
            # must not suppress this distinct original strict error.
            rows[0]['forward_path']='/repo/libnixie_sidecar.so'
            contents={'llm.log':'\n'.join(map(json.dumps,rows)),
                      'daemon.trace.log':'\n'.join('NIXIE_EVENT '+json.dumps(e) for e in daemon)}
            for file,content in contents.items():(folder/file).write_text(content)
            result=validate_with_completion_exceptions(folder,exit_codes_by_pid=codes)
            self.assertEqual(result['strict_report']['status'],'FAIL')
            self.assertEqual(result['status'],'FAIL')
            self.assertTrue(any('Forward target' in e for e in result['errors']))
            for file,content in contents.items():self.assertEqual((folder/file).read_text(),content)

    def test_separate_report_passes_and_preserves_strict_fail(self):
        rows,daemon,codes=fixture()
        with tempfile.TemporaryDirectory() as name:
            folder=Path(name)
            for row in rows:row.pop('_origin')
            (folder/'llm.log').write_text('\n'.join(map(json.dumps,rows)))
            (folder/'daemon.trace.log').write_text('\n'.join('NIXIE_EVENT '+json.dumps(e) for e in daemon))
            result=validate_with_completion_exceptions(folder,exit_codes_by_pid=codes)
            self.assertEqual(result['strict_report']['status'],'FAIL')
            self.assertEqual(result['status'],'PASS',result)
            self.assertEqual(result['classification'],'PASS_WITH_PROVEN_POST_COMPLETION_OS_DEATH')

    def test_no_successful_ack_cannot_be_cleared_by_valid_terminal_exit_proof(self):
        rows,daemon,codes=fixture()
        rows=[r for r in rows if r.get('sequence')!=1]
        with tempfile.TemporaryDirectory() as name:
            folder=Path(name)
            for row in rows:row.pop('_origin')
            (folder/'llm.log').write_text('\n'.join(map(json.dumps,rows)))
            (folder/'daemon.trace.log').write_text('\n'.join('NIXIE_EVENT '+json.dumps(e) for e in daemon))
            result=validate_with_completion_exceptions(folder,exit_codes_by_pid=codes)
            self.assertEqual(result['completion_exit_proof']['status'],'PASS')
            self.assertEqual(len(result['completion_exit_proof']['exceptions']),1)
            self.assertEqual(result['strict_report']['successful_quiescence_pairs'],0)
            self.assertEqual(result['status'],'FAIL')
            self.assertIn('No successful matching quiescence pairs',result['errors'])


if __name__=='__main__':unittest.main()

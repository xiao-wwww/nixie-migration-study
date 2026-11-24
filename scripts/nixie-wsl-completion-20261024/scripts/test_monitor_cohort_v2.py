"""Independent CPU integration checks; every resource/GPU/daemon operation mocked."""
import contextlib,io,json,tempfile,unittest
from pathlib import Path
from unittest import mock
import launcher as h
import monitor_cohort_v2 as m
import run_persistent_monitor_cohorts as driver

OBS=dict(mem_available_bytes=8*h.MIB*1024,swap_free_bytes=2*h.MIB*1024,gpu_free_bytes=6*h.MIB*1024,monitor={'fixture':True})

class Installed(unittest.TestCase):
    def setUp(self):
        p=mock.patch.object(m.probe,'persistent',side_effect=lambda *a,**kw:contextlib.nullcontext())
        p.start();self.addCleanup(p.stop)
    def test_slow_receipt_write_never_returns_stale_reading(self):
        with tempfile.TemporaryDirectory() as td,mock.patch.object(m.probe,'resources',return_value=OBS):
            with m.installed(td):
                with mock.patch.object(m.time,'monotonic_ns',side_effect=[1,2,3_000_000_002,3_000_000_003]):
                    with self.assertRaisesRegex(m.probe.ProbeError,'resource_receipt_write_stale'):
                        h.resources()
            self.assertEqual([json.loads(x)['success'] for x in Path(td,'monitor-queries.jsonl').read_text().splitlines()],[True,False])
    def test_success_receipt_and_metadata_identity(self):
        with tempfile.TemporaryDirectory() as td,mock.patch.object(m.probe,'resources',return_value=OBS) as probe:
            root=Path(td);folder=root/'identity';out=root/'capacity-runs'/'new';out.mkdir(parents=True)
            data={'backend':'native'};original_resources=h.resources;original_save=h.save_json
            with m.installed(folder) as ident:
                self.assertEqual(h.resources(),OBS);h.save_json(out/'metadata.json',data)
            self.assertIs(h.resources,original_resources);self.assertIs(h.save_json,original_save)
            self.assertEqual(data,{'backend':'native'})
            self.assertEqual(json.loads((out/'metadata.json').read_text())['monitor_identity'],ident)
            self.assertTrue(json.loads((folder/'monitor-queries.jsonl').read_text())['success'])
            probe.assert_called_once_with(env=h.ENV)
    def test_unknown_error_rethrown_and_restore(self):
        for exc in [m.probe.ProbeError('query_timeout'),m.probe.ProbeError('invalid_probe_json'),ValueError('unknown'),KeyboardInterrupt()]:
            with self.subTest(error=type(exc).__name__),tempfile.TemporaryDirectory() as td:
                original=h.resources
                with mock.patch.object(m.probe,'resources',side_effect=exc):
                    with self.assertRaises(type(exc)):
                        with m.installed(td):h.resources()
                self.assertIs(h.resources,original)
                self.assertFalse(json.loads(Path(td,'monitor-queries.jsonl').read_text())['success'])
    def test_no_cached_observation_on_second_failure(self):
        with tempfile.TemporaryDirectory() as td,mock.patch.object(m.probe,'resources',side_effect=[OBS,m.probe.ProbeError('query_timeout')]):
            with m.installed(td):
                self.assertEqual(h.resources(),OBS)
                with self.assertRaises(m.probe.ProbeError):h.resources()
            self.assertEqual([json.loads(x)['success'] for x in Path(td,'monitor-queries.jsonl').read_text().splitlines()],[True,False])
    def test_existing_query_log_refuses_reuse_without_patching_functions(self):
        with tempfile.TemporaryDirectory() as td:
            Path(td,'monitor-queries.jsonl').write_text('ORIGINAL_QUERY_RECEIPT')
            original=h.resources
            with self.assertRaises(FileExistsError):
                with m.installed(td):self.fail('must not enter reused cohort')
            self.assertIs(h.resources,original)
            self.assertEqual(Path(td,'monitor-queries.jsonl').read_text(),'ORIGINAL_QUERY_RECEIPT')
    def test_body_failure_restores_save(self):
        with tempfile.TemporaryDirectory() as td:
            original=h.save_json
            with self.assertRaises(RuntimeError):
                with m.installed(td):raise RuntimeError('run failure')
            self.assertIs(h.save_json,original)

class Driver(unittest.TestCase):
    def setUp(self):
        p=mock.patch.object(m.probe,'persistent',side_effect=lambda *a,**kw:contextlib.nullcontext())
        p.start();self.addCleanup(p.stop)
    def execute(self,phase='native',source='PASS',validation='PASS',probe_failure=False):
        temp=tempfile.TemporaryDirectory();self.addCleanup(temp.cleanup);root=Path(temp.name)
        (root/'capacity-selected-quantum.json').write_text(json.dumps({'1':{'quantum_ms':250},'2':{'quantum_ms':250}}))
        old=root/'old-cohort';old.mkdir();(old/'results.json').write_text('OLD_IMMUTABLE_RESULT')
        calls=[]
        def case(*args,**kwargs):
            calls.append((args,kwargs));h.resources()
            d=root/'capacity-runs'/('new-'+str(len(calls)));d.mkdir(parents=True)
            h.save_json(d/'metadata.json',{'backend':'native'});return d,{'status':source}
        with contextlib.ExitStack() as stack:
            stack.enter_context(mock.patch.object(h,'ROOT',root));stack.enter_context(mock.patch.object(h,'mirror'))
            stack.enter_context(mock.patch.object(h,'stamp',return_value='cpu-fixture'))
            stack.enter_context(mock.patch.object(driver,'solo_demand',return_value=(3*h.MIB*1024,[])))
            stack.enter_context(mock.patch.object(driver,'case',side_effect=case));stack.enter_context(mock.patch.object(driver,'mixed_case',side_effect=AssertionError('not requested')))
            stack.enter_context(mock.patch.object(driver,'validate',return_value={'status':validation}))
            daemon=stack.enter_context(mock.patch.object(driver,'start_bounded'));stack.enter_context(mock.patch.object(driver,'restore'))
            stack.enter_context(mock.patch.object(driver,'backend_gate',return_value={'gate_pass':True,'status':'NOT_APPLICABLE_NO_MIGRATION'}))
            stack.enter_context(mock.patch.object(m.probe,'resources',side_effect=m.probe.ProbeError('query_timeout') if probe_failure else None,return_value=OBS))
            stack.enter_context(mock.patch('sys.argv',['run_direct_monitor_cohorts.py',phase]));stack.enter_context(contextlib.redirect_stdout(io.StringIO()))
            error=None
            try:driver.main()
            except BaseException as exc:error=exc
        folder=root/'direct-monitor-cohorts'/('cpu-fixture-'+phase)
        self.assertEqual((old/'results.json').read_text(),'OLD_IMMUTABLE_RESULT')
        return folder,calls,error,daemon.call_count
    def test_native_new_cohort_does_not_pool_old_results(self):
        folder,calls,error,daemons=self.execute();self.assertIsNone(error);self.assertEqual(len(calls),18);self.assertEqual(daemons,0)
        self.assertEqual(json.loads((folder/'completion.json').read_text()),{'status':'PASS','attempted':18,'planned':18})
        self.assertEqual(len(json.loads((folder/'summary.json').read_text())),18)
    def test_unknown_probe_aborts_before_admission_and_no_next_case(self):
        folder,calls,error,_=self.execute(probe_failure=True)
        self.assertIsInstance(error,m.probe.ProbeError);self.assertEqual(len(calls),1)
        self.assertEqual(json.loads((folder/'completion.json').read_text())['status'],'FAIL')
        self.assertFalse(json.loads((folder/'monitor-queries.jsonl').read_text())['success'])
    def test_first_executed_failure_stops_phase(self):
        folder,calls,error,_=self.execute(source='FAIL',validation='FAIL')
        self.assertIsInstance(error,AssertionError);self.assertEqual(len(calls),1)
        self.assertEqual(json.loads((folder/'summary.json').read_text())[0]['status'],'FAIL')
    def test_independent_validation_failure_stops_phase(self):
        folder,calls,error,_=self.execute(source='PASS',validation='FAIL')
        self.assertIsInstance(error,AssertionError);self.assertEqual(len(calls),1)
    def test_native_preflight_rejections_remain_in_denominator(self):
        folder,calls,error,_=self.execute(source='NOT_RUN_SAFETY',validation='NOT_RUN_SAFETY')
        self.assertIsNone(error);self.assertEqual(len(json.loads((folder/'summary.json').read_text())),18)
    def test_shutdown_failure_cannot_commit_successful_cohort(self):
        @contextlib.contextmanager
        def fail_on_close(*args,**kwargs):
            yield
            raise m.probe.ProbeError('shutdown_timeout')
        with mock.patch.object(m.probe,'persistent',side_effect=fail_on_close):
            folder,calls,error,_=self.execute()
        self.assertIsInstance(error,m.probe.ProbeError);self.assertEqual(len(calls),18)
        self.assertEqual(json.loads((folder/'completion.json').read_text())['status'],'FAIL')
        self.assertTrue(all(row['status']=='PASS' for row in json.loads((folder/'summary.json').read_text())))

if __name__=='__main__':unittest.main()


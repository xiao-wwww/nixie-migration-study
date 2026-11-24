import json
from contextlib import contextmanager
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import run_three_job_capacity as runner

M=1024**2


class ThreeJobSafetyTests(unittest.TestCase):
    def test_longest_actual_mount_and_tmpfs_rejection(self):
        mounts='1 0 8:1 / / rw - ext4 /dev/sda rw\n2 1 0:2 / /tmp rw - tmpfs tmpfs rw\n'
        with self.assertRaises(runner.GuardRefusal):runner.mount_for('/tmp/nixie.pagebuffer',mounts)
        self.assertEqual(runner.mount_for('/var/test',mounts)['filesystem'],'ext4')

    def test_mount_escape_and_unknown_filesystem_fail_closed(self):
        mounts='1 0 8:1 / / rw - ext4 /dev/sda rw\n2 1 8:2 / /tmp/with\\040space rw - xfs /dev/sdb rw\n'
        self.assertEqual(runner.mount_for('/tmp/with space/file',mounts)['device'],'/dev/sdb')
        with self.assertRaises(runner.GuardRefusal):runner.mount_for('/tmp/f','1 0 0:1 / / rw - mysteryfs unknown rw')

    def test_launch_and_during_disk_floors_are_distinct(self):
        good=dict(gpu_free_bytes=6272*M,mem_available_bytes=4000*M)
        self.assertEqual(runner.check_resources(good,dict(free_bytes=12*runner.GIB),True)['gpu_free_bytes'],6272*M)
        with self.assertRaises(runner.GuardRefusal):runner.check_resources(good,dict(free_bytes=12*runner.GIB-1),True)
        runner.check_resources(good,dict(free_bytes=2*runner.GIB))
        with self.assertRaises(runner.GuardRefusal):runner.check_resources(good,dict(free_bytes=2*runner.GIB-1))

    def test_unknown_boolean_gpu_or_low_ram_never_admitted(self):
        for gpu in (None,True,1024*M-1):
            with self.assertRaises(runner.GuardRefusal):
                runner.check_resources(dict(gpu_free_bytes=gpu,mem_available_bytes=4000*M),dict(free_bytes=20*runner.GIB))
        with self.assertRaises(runner.GuardRefusal):
            runner.check_resources(dict(gpu_free_bytes=6272*M,mem_available_bytes=1536*M-1),dict(free_bytes=20*runner.GIB))

    def test_wrapper_restores_original_on_guard_failure(self):
        with tempfile.TemporaryDirectory() as directory:
            original=lambda:dict(gpu_free_bytes=None,mem_available_bytes=4000*M)
            with patch.object(runner.capacity,'physical',original),patch.object(runner,'disk_sample',return_value=dict(free_bytes=20*runner.GIB)):
                with self.assertRaises(runner.GuardRefusal):
                    with runner.guarded_physical(Path(directory)/'guards.jsonl') as guard:guard()
                self.assertIs(runner.capacity.physical,original)
                row=json.loads((Path(directory)/'guards.jsonl').read_text())
                self.assertFalse(row['success']);self.assertIsNone(row['resource']['gpu_free_bytes'])

    def test_original_query_timeout_is_not_swallowed_or_retried(self):
        with tempfile.TemporaryDirectory() as directory:
            with patch.object(runner.capacity,'physical',side_effect=TimeoutError('three seconds')) as original:
                with self.assertRaises(TimeoutError):
                    with runner.guarded_physical(Path(directory)/'guards.jsonl') as guard:guard()
                self.assertEqual(original.call_count,1)

    def fixture_holds(self,directory,early=False):
        for i in range(3):
            job='train'+str(i);ready=dict(event='first_step_ready',monotonic_ns=10+i)
            released=dict(event='first_step_released',monotonic_ns=25+i)
            (directory/(job+'.log')).write_text(json.dumps(ready)+'\n'+json.dumps(released)+'\n')
            (directory/(job+'.first-step-ready.json')).write_text(json.dumps(ready))
            (directory/(job+'.continue.json')).write_text(json.dumps(dict(allow=True,monotonic_ns=11 if early and i==0 else 20+i)))

    def test_three_way_hold_uses_first_continue_not_long_lifetime(self):
        with tempfile.TemporaryDirectory() as directory:
            path=Path(directory);self.fixture_holds(path)
            result=runner.held_state_check(path)
            self.assertEqual(result['status'],'PASS');self.assertEqual(result['held_before_any_continue_ns'],8)
            self.fixture_holds(path,early=True)
            self.assertEqual(runner.held_state_check(path)['status'],'FAIL')

    def test_changed_raw_ready_not_accepted(self):
        with tempfile.TemporaryDirectory() as directory:
            path=Path(directory);self.fixture_holds(path)
            (path/'train2.first-step-ready.json').write_text(json.dumps(dict(event='first_step_ready',monotonic_ns=1)))
            self.assertEqual(runner.held_state_check(path)['status'],'FAIL')

    def test_design_math_and_immutable_worker(self):
        design=runner.read(runner.h.SCRIPTS.parent/runner.DESIGN_NAME)
        self.assertEqual(runner.sha(runner.h.SCRIPTS.parent/runner.DESIGN_NAME),runner.DESIGN_SHA256)
        self.assertEqual(runner.sha(runner.h.SCRIPTS/'capacity_worker.py'),design['worker_sha256'])
        self.assertEqual(design['native_concurrent_projection_bytes'],3*design['native_admission_peak_bytes_per_job'])
        self.assertEqual(design['distinct_training_state_bytes_all_jobs'],3*design['distinct_training_state_bytes_per_job'])
        self.assertEqual(design['configuration']['required_gpu_free_before_nixie_launch_bytes'],(4096+3*384+1024)*M)

    def test_failure_stops_before_nixie_and_restores_without_retry(self):
        design=runner.read(runner.h.SCRIPTS.parent/runner.DESIGN_NAME)
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory);mirror=root/'mirror';mirror.mkdir()
            (root/runner.DESIGN_NAME).write_text(json.dumps(design))
            (root/'build-manifest.json').write_text('{}');(root/'current-daemon.json').write_text('{}')
            prepared=dict(design=design,design_receipt=dict(sha256='fixture'),scripts={'fixture':'unchanged'},build={})
            calls=[]
            def fake_case(*args,**kwargs):
                calls.append(args[3]);folder=root/'capacity-runs'/str(len(calls));folder.mkdir(parents=True)
                return folder,dict(status='NOT_RUN_SAFETY' if len(calls)==1 else 'FAIL',exit_codes={})
            def fake_validate(folder,*args,**kwargs):
                return dict(status='NOT_RUN_SAFETY' if folder.name=='1' else 'FAIL')
            @contextmanager
            def fake_monitor(folder):
                (folder/'monitor-queries.jsonl').write_text('')
                yield {'cohort':'TEST_CPU_ONLY'}
            with patch.object(runner.h,'ROOT',root),patch.object(runner.h,'MIRROR',mirror),\
                 patch.object(runner,'prepare',return_value=prepared),patch.object(runner,'hashes',return_value={'fixture':'unchanged'}),\
                 patch.object(runner.h,'command',return_value=(0,'[]')),patch.object(runner.h,'mirror'),\
                 patch.object(runner,'restore',return_value={}) as restore,\
                 patch.object(runner,'start_bounded') as start,patch.object(runner.capacity,'case',side_effect=fake_case),\
                 patch.object(runner,'validate',side_effect=fake_validate),\
                 patch('monitor_cohort.installed',side_effect=fake_monitor),patch('monitor_cohort.identity',return_value={'cohort':'TEST_CPU_ONLY'}),\
                 patch.object(runner.capacity,'physical',return_value=dict(gpu_free_bytes=6300*M,mem_available_bytes=6000*M)) as physical,\
                 patch.object(runner,'disk_sample',return_value=dict(free_bytes=20*runner.GIB)),patch('builtins.print'):
                result=runner.run('direct-nvml')
                self.assertEqual(result['status'],'FAIL');self.assertEqual(calls,['native-concurrent','native-admission'])
                self.assertEqual(restore.call_count,2);start.assert_not_called()
                self.assertIs(runner.capacity.physical,physical)
                self.assertEqual([r['status'] for r in result['rows']],['NOT_RUN_SAFETY','FAIL'])
                with self.assertRaises(FileExistsError):runner.run('direct-nvml')  # No repeat-until-PASS in this cohort.

    def test_execute_cannot_silently_use_legacy_monitor(self):
        with self.assertRaises(ValueError):runner.run()

    def test_persistent_provider_is_explicit_and_does_not_enter_probe_during_selection(self):
        with patch('monitor_cohort_v2.installed') as persistent_install,patch('monitor_cohort_v2.identity') as persistent_identity,\
             patch('monitor_cohort.installed') as direct_install,patch('monitor_cohort.identity') as direct_identity:
            self.assertEqual(runner.monitor_api('persistent-nvml'),(persistent_install,persistent_identity))
            self.assertEqual(runner.monitor_api('direct-nvml'),(direct_install,direct_identity))
            persistent_install.assert_not_called();persistent_identity.assert_not_called()
            direct_install.assert_not_called();direct_identity.assert_not_called()
        for value in (None,'legacy','PERSISTENT_NVML_V2',''):
            with self.assertRaises(ValueError):runner.monitor_api(value)

    def test_both_provider_sources_are_frozen_dependencies_without_changing_original_plan(self):
        self.assertTrue({'monitor_cohort.py','nvml_memory_probe.py','monitor_cohort_v2.py',
            'nvml_persistent_probe.py'}.issubset(set(runner.DEPENDENCIES)))
        self.assertEqual(runner.sha(runner.h.SCRIPTS.parent/runner.DESIGN_NAME),runner.DESIGN_SHA256)


if __name__=='__main__':unittest.main()

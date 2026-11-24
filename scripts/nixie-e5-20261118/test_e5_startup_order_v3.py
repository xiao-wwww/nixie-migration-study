"""Small pure-CPU startup-order fixtures; never import or launch controller."""
import ast
import copy
from pathlib import Path
import unittest

BASE=Path(__file__).resolve().parent
v3=ast.parse((BASE/'e5_cohort_case_v3.py').read_text())
namespace={}
exec(compile(ast.Module(body=[n for n in v3.body if isinstance(n,ast.FunctionDef) and n.name=='validate_startup_order'],type_ignores=[]),'<startup predicate>','exec'),namespace)
validate=namespace['validate_startup_order']
GIB=1024**3


def fixture():
    identity={'100':dict(pid=100,starttime_ticks=200,pgid=100)}
    before=dict(stage='before_daemon',monotonic_ns=20,daemon_identities={},manifest_exists=False,
        sample=dict(start_ns=19,end_ns=20,windows_minimum_bytes=4*GIB,windows_available_bytes=5*GIB))
    after=dict(stage='daemon_unopened',monotonic_ns=24,daemon_identities=identity,manifest_exists=False,registry_observed=[],
        sample=dict(start_ns=23,end_ns=24,windows_minimum_bytes=GIB,windows_available_bytes=3*GIB))
    ready=dict(stage='all_cpu_ready_unopened',monotonic_ns=28,daemon_identities=identity,manifest_exists=False,registry_observed=[],
        sample=dict(start_ns=27,end_ns=28,windows_minimum_bytes=GIB,windows_available_bytes=2*GIB))
    published=dict(stage='manifest_published',monotonic_ns=29,manifest_exists=True,manifest_sha256='a'*64)
    opened=dict(stage='open_complete_zero_registry',monotonic_ns=32,manifest_exists=True,manifest_sha256='a'*64,
        registry_observed=[],open_completed_monotonic_ns=30,inventory_completed_monotonic_ns=31)
    receipt=dict(phase='calibration',events=[before,after,ready,published,opened],
        daemon_start=dict(begin_ns=21,end_ns=22,status='PASS',manifest_absent_at_begin=True,daemon_pid=100))
    cpu={r:dict(monotonic_ns=t) for r,t in zip('ABC',[25,26,27])}
    return receipt,cpu


class StartupFixtures(unittest.TestCase):
    def test_actual_pre4_post_runtime1_passes(self):validate(*fixture())
    def test_pre_start_floor_cannot_be_lowered(self):
        receipt,cpu=fixture();receipt['events'][0]['sample']['windows_available_bytes']=3*GIB
        with self.assertRaises(ValueError):validate(receipt,cpu)
    def test_cpu_before_daemon_is_not_new_order(self):
        receipt,cpu=fixture();cpu['A']['monotonic_ns']=18
        with self.assertRaises(ValueError):validate(receipt,cpu)
    def test_premature_manifest_rejected(self):
        receipt,cpu=fixture();receipt['events'][1]['manifest_exists']=True
        with self.assertRaises(ValueError):validate(receipt,cpu)
    def test_registered_cpu_role_before_open_rejected(self):
        receipt,cpu=fixture();receipt['events'][2]['registry_observed']=[dict(pid=11)]
        with self.assertRaises(ValueError):validate(receipt,cpu)
    def test_open_before_manifest_rejected(self):
        receipt,cpu=fixture();receipt['events'][4]['open_completed_monotonic_ns']=28
        with self.assertRaises(ValueError):validate(receipt,cpu)
    def test_cpu_probe_still_requires_no_daemon(self):
        receipt=dict(phase='cpu_preload',events=[dict(stage='cpu_probe_all_ready',manifest_exists=False,daemon_identities={})])
        validate(receipt,{})
        receipt['events'][0]['daemon_identities']={'100':{}}
        with self.assertRaises(ValueError):validate(receipt,{})
    def test_all_v2_compute_and_hash_predicates_are_unchanged(self):
        v2=ast.parse((BASE/'e5_cohort_case_v2.py').read_text())
        for name in ('sha','complete_trace_prefix','covered_compute_prefix','required_symbol_bindings'):
            old=next(n for n in v2.body if isinstance(n,ast.FunctionDef) and n.name==name)
            new=next(n for n in v3.body if isinstance(n,ast.FunctionDef) and n.name==name)
            self.assertEqual(ast.dump(old),ast.dump(new))


if __name__=='__main__':unittest.main()

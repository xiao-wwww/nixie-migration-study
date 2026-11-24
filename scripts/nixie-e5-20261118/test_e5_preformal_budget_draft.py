"""Tiny synthetic arithmetic checks; fixture numbers select no real budget."""
import copy
import json
from pathlib import Path
import unittest
import e5_preformal_gates_audit_draft as d

def fixture():
    selection=dict(managed_budget_bytes=400*d.MIB,capacity_margin_bytes=8*d.MIB,
                   role_quota_bytes=dict(A=128*d.MIB,B=256*d.MIB,C=256*d.MIB),
                   role_margin_bytes=dict(A=0,B=0,C=0),shmem_bytes=512*d.MIB)
    rows=[]
    for arrival in ('steady','burst'):
        for strategy in ('wait','global','local'):
            rows.append(dict(repeat=1,arrival=arrival,strategy=strategy,
                             pair_upper_bytes={name:280*d.MIB for name in ('AB','AC','AB_restore')},
                             role_reservation_upper_bytes=dict(A=96*d.MIB,B=184*d.MIB,C=184*d.MIB),
                             ABC_counterfactual_lower_bytes=448*d.MIB,B_reclaimed_bytes=176*d.MIB,
                             shared_interval_ns=[10,20],C_total_steps=64,B_total_steps=64,A_requests=48,
                             B_positive_both_directions=True))
    return rows,selection

class BudgetDraftTests(unittest.TestCase):
    def test_six_exact_rows_arithmetic_only(self):
        rows,s=fixture();value=d.evaluate_budget(rows,s)
        self.assertEqual(value['status'],'PASS_ARITHMETIC_ONLY');self.assertEqual(len(value['migration_cases']),4)
        self.assertFalse(value['physical_GPU_OOM_claim'])
    def reject(self,mutator):
        rows,s=fixture();mutator(rows,s)
        with self.assertRaises((ValueError,KeyError)):d.evaluate_budget(rows,s)
    def test_missing_original_row_rejected(self):self.reject(lambda rows,s:rows.pop())
    def test_duplicate_mode_cannot_fill_denominator(self):self.reject(lambda rows,s:rows.__setitem__(5,copy.deepcopy(rows[4])))
    def test_no_positive_full_training_deficit_rejected(self):self.reject(lambda rows,s:rows[1].update(ABC_counterfactual_lower_bytes=s['managed_budget_bytes']))
    def test_reclaim_insufficient_rejected(self):self.reject(lambda rows,s:rows[1].update(B_reclaimed_bytes=16*d.MIB))
    def test_shared_lifetime_empty_rejected(self):self.reject(lambda rows,s:rows[1].update(shared_interval_ns=[20,20]))
    def test_pair_upper_plus_margin_must_fit(self):self.reject(lambda rows,s:s.update(capacity_margin_bytes=121*d.MIB))
    def test_quota_is_not_only_pressure_proof(self):self.reject(lambda rows,s:rows[1].pop('ABC_counterfactual_lower_bytes'))
    def test_strict_SHM_reserve_boundary_rejected(self):self.reject(lambda rows,s:s.update(shmem_bytes=432*d.MIB))
    def test_full_64_steps_required(self):self.reject(lambda rows,s:rows[2].update(C_total_steps=1))
    def test_successful_both_copy_directions_required(self):self.reject(lambda rows,s:rows[4].update(B_positive_both_directions=False))
    def test_formal_entry_is_still_disabled(self):
        result=d.audit_formal_admission(None,None,None,None,None)
        self.assertFalse(result['formal_admission_eligible']);self.assertEqual(result['status'],'DRAFT_EXECUTION_DISABLED')

if __name__=='__main__':
    result=unittest.TextTestRunner(verbosity=2).run(unittest.defaultTestLoader.loadTestsFromTestCase(BudgetDraftTests))
    value=dict(schema='e5-preformal-budget-draft-cpu-checks-v1',status='PASS' if result.wasSuccessful() else 'FAIL',
               tests=result.testsRun,failures=len(result.failures),errors=len(result.errors),checker_sha256=d.sha(d.__file__),
               formal_admission_eligible=False,real_scientific_parameters_selected=False,GPU_or_WSL_executed=False)
    Path(__file__).with_name('e5-preformal-budget-draft-cpu-checks-v1.json').write_text(json.dumps(value,indent=2)+'\n')
    raise SystemExit(0 if result.wasSuccessful() else 1)

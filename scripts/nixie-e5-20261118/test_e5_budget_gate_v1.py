import copy
import importlib.util
from pathlib import Path
import unittest

spec = importlib.util.spec_from_file_location('budget', Path(__file__).with_name('e5_budget_gate_v1.py'))
m = importlib.util.module_from_spec(spec); spec.loader.exec_module(m)
M = m.MIB


def fixture():
    selection = dict(m.RULE, selected_managed_cap_bytes=192*M,
        selected_role_quota_bytes=dict(A=104*M, B=88*M, C=88*M),
        selected_SHM_bytes=384*M, strict_SHM_reserve_bytes=256*M)
    rows = []
    for arrival in ('steady', 'burst'):
        for strategy in ('wait', 'global', 'local'):
            rows.append(dict(repeat=1, arrival=arrival, strategy=strategy, hard_status='PASS', scene_status='PASS',
                complete_work=dict(A_requests=48, A_tokens_per_request=16, B_total_steps=64, C_total_steps=64),
                managed_budget_bytes=192*M, quota_bytes=dict(A=104*M, B=88*M, C=88*M), shmem_bytes=384*M,
                pair_conservative_upper_bytes=dict(AB=168*M, AC=168*M, AB_restore=168*M),
                role_reservation_upper_bytes=dict(A=92*M, B=76*M, C=76*M),
                maximum_counterfactual_ABC_bytes=None if strategy == 'wait' else 244*M,
                B_exact_sealed_bytes=76*M, qualified_intervals=1, positive_whole_B_both_directions=True))
    return rows, selection


class BudgetTests(unittest.TestCase):
    def test_six_complete(self):
        out = m.evaluate_six_pilots(*fixture())
        self.assertEqual(out['minimum_four_case_counterfactual_ABC_lower_bytes'], 244*M)

    def test_predeclared_candidate_formula(self):
        self.assertEqual(m.candidate_formula(dict(A=92*M, B=76*M, C=76*M), 168*M),
                         dict(selected_managed_cap_bytes=192*M, selected_role_quota_bytes=dict(A=104*M, B=88*M, C=88*M)))

    def test_missing_original_pilot(self):
        rows, selection = fixture()
        with self.assertRaises(ValueError): m.evaluate_six_pilots(rows[:-1], selection)

    def test_duplicate_does_not_fill_denominator(self):
        rows, selection = fixture(); rows[-1] = rows[-2]
        with self.assertRaises(ValueError): m.evaluate_six_pilots(rows, selection)

    def test_scene_miss_not_waived(self):
        rows, selection = fixture(); rows[0]['scene_status'] = 'NOT_COVERED'
        with self.assertRaises(ValueError): m.evaluate_six_pilots(rows, selection)

    def test_hard_failure_not_waived(self):
        rows, selection = fixture(); rows[-1]['hard_status'] = 'FAIL'
        with self.assertRaises(ValueError): m.evaluate_six_pilots(rows, selection)

    def test_no_margin_lowering(self):
        rows, selection = fixture(); selection['pair_margin_bytes'] = 23*M
        with self.assertRaises(ValueError): m.evaluate_six_pilots(rows, selection)

    def test_full_C_work_not_initialization(self):
        rows, selection = fixture(); rows[1]['complete_work']['C_total_steps'] = 1
        with self.assertRaises(ValueError): m.evaluate_six_pilots(rows, selection)

    def test_final_peak_over_margin_rejected_without_resize(self):
        rows, selection = fixture(); rows[1]['role_reservation_upper_bytes']['A'] += 1
        rows[1]['pair_conservative_upper_bytes'] = dict(AB=168*M+1, AC=168*M+1, AB_restore=168*M+1)
        with self.assertRaises(ValueError): m.evaluate_six_pilots(rows, selection)

    def test_nonpositive_deficit(self):
        rows, selection = fixture(); rows[1]['maximum_counterfactual_ABC_bytes'] = 192*M
        with self.assertRaises(ValueError): m.evaluate_six_pilots(rows, selection)

    def test_deficit_beyond_B(self):
        rows, selection = fixture(); rows[1]['maximum_counterfactual_ABC_bytes'] = 269*M
        with self.assertRaises(ValueError): m.evaluate_six_pilots(rows, selection)

    def test_wait_cannot_supply_joint_lower_bound(self):
        rows, selection = fixture(); rows[0]['maximum_counterfactual_ABC_bytes'] = 244*M
        with self.assertRaises(ValueError): m.evaluate_six_pilots(rows, selection)

    def test_strict_SHM_boundary(self):
        rows, selection = fixture(); selection['selected_SHM_bytes'] = 332*M
        for row in rows: row['shmem_bytes'] = 332*M
        with self.assertRaises(ValueError): m.evaluate_six_pilots(rows, selection)

    def test_reverse_copy_required(self):
        rows, selection = fixture(); rows[1]['positive_whole_B_both_directions'] = False
        with self.assertRaises(ValueError): m.evaluate_six_pilots(rows, selection)

    def test_pilot_budget_cannot_be_substituted(self):
        rows, selection = fixture(); rows[1]['managed_budget_bytes'] = 384*M
        with self.assertRaises(ValueError): m.evaluate_six_pilots(rows, selection)


if __name__ == '__main__': unittest.main()

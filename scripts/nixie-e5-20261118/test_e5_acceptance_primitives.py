"""Small CPU-only boundary tests; synthetic evidence never authorizes E5 runs."""
import copy
import json
from pathlib import Path
import unittest

import e5_acceptance_primitives as p


class E5Primitives(unittest.TestCase):
    def budget(self):
        return dict(accounting_basis="managed-live-page-bytes-v1", capacity_bytes=290,
                    managed_margin_bytes=10, b_reclaimable_bytes=140,
                    shm_available_bytes=200, shm_reserve_bytes=40,
                    state_bytes=dict(A=100, B=140, C=130),
                    pair_peak_bytes=dict(AB=270, AC=260, AB_restore=275))

    def test_budget_feasible_and_no_interval(self):
        value = self.budget()
        good = p.audit_budget(value)
        self.assertEqual(good["status"], "PASS")
        self.assertEqual(good["evidence"]["C_deficit_bytes"], 80)
        value["pair_peak_bytes"]["AC"] = 380
        self.assertEqual(p.audit_budget(value)["status"], "FAIL")

    def test_budget_reclaimable_and_staging(self):
        value = self.budget()
        value["b_reclaimable_bytes"] = 70
        self.assertEqual(p.audit_budget(value)["status"], "FAIL")
        value = self.budget()
        value["shm_available_bytes"] = 179
        self.assertEqual(p.audit_budget(value)["status"], "FAIL")

    def test_budget_forbids_boolean_or_triple_fit(self):
        value = self.budget()
        value["capacity_bytes"] = True
        self.assertEqual(p.audit_budget(value)["status"], "FAIL")
        value["capacity_bytes"] = 370
        self.assertEqual(p.audit_budget(value)["status"], "FAIL")

    def test_arrivals_exact_pattern_and_no_retiming(self):
        for pattern in ("steady", "burst"):
            values = [dict(request_id=i, scheduled_ns=100 + off, emitted_ns=101 + off)
                      for i, off in enumerate(p.offsets(pattern))]
            self.assertEqual(p.audit_arrivals(pattern, 100, values)["status"], "PASS")
            values[5]["scheduled_ns"] += 1
            self.assertEqual(p.audit_arrivals(pattern, 100, values)["status"], "FAIL")

    def test_pending_uses_actual_emission_and_preserves_miss(self):
        rows = [dict(request_id=0, emitted_ns=90, done_ns=105),
                dict(request_id=1, emitted_ns=110, done_ns=140),
                dict(request_id=2, emitted_ns=130, done_ns=150)]
        value = p.pending_in_window(rows, 100, 120)
        self.assertEqual(value["status"], "PASS")
        self.assertEqual(value["evidence"]["pending_at_start"], [0])
        self.assertEqual(value["evidence"]["arrived_during_window"], [1])
        self.assertEqual(p.pending_in_window(rows, 160, 180)["status"], "NOT_COVERED")

    def test_state_manifest_rejects_optimizer_difference_and_missing_buffer_category(self):
        state = dict(tensors=[dict(path="model.weight", dtype="float32", shape=[1], nbytes=4, sha256="a" * 64)],
                     scalars={"optimizer.step": 64}, rng={"cpu": "abc"}, data_cursor=64,
                     includes={k: True for k in ("model_parameters", "model_buffers", "optimizer_tensors", "optimizer_scalars", "gradients")})
        self.assertEqual(p.compare_state_manifests(state, copy.deepcopy(state))["status"], "PASS")
        other = copy.deepcopy(state)
        other["scalars"]["optimizer.step"] = 63
        self.assertEqual(p.compare_state_manifests(state, other)["status"], "FAIL")
        other = copy.deepcopy(state)
        other["includes"].pop("model_buffers")
        self.assertEqual(p.compare_state_manifests(state, other)["status"], "FAIL")

    def test_step_accounting_total64_not65(self):
        rows = [dict(step=i, completed_ns=50 if i == 1 else 100 + i,
                     batch_size=128, optimizer_completed=True) for i in range(1, 65)]
        self.assertEqual(p.audit_step_accounting("B", rows, 100)["status"], "PASS")
        self.assertEqual(p.audit_step_accounting("C", rows, 100)["status"], "FAIL")
        rows[0]["completed_ns"] = 101
        self.assertEqual(p.audit_step_accounting("C", rows, 100)["status"], "PASS")
        self.assertEqual(p.audit_step_accounting("B", rows, 100)["status"], "FAIL")
        rows.append(dict(step=65, completed_ns=200, batch_size=128, optimizer_completed=True))
        self.assertEqual(p.audit_step_accounting("C", rows, 100)["status"], "FAIL")

    def timeline(self):
        return dict(epoch_ns=1, C_arrival_emitted_ns=5, B_evict_requested_ns=6,
                    B_D2H_begin_ns=7, B_D2H_end_ns=8, B_copied_publication_ns=9,
                    C_admitted_ns=10, C_first_cuda_ns=11, C_first_useful_step_ns=12,
                    C_last_useful_step_ns=20, C_verification_complete_ns=21, C_gpu_release_complete_ns=22,
                    B_restore_requested_ns=23, B_H2D_begin_ns=24, B_H2D_end_ns=25,
                    B_restore_publication_ns=26, B_first_resumed_step_ns=27,
                    B_last_useful_step_ns=30, B_gpu_release_complete_ns=31,
                    B_step_at_evict=1, B_D2H_bytes=140, B_H2D_bytes=140,
                    A_migration_bytes=0, A_stop_count=0)

    def test_restore_requires_actual_C_release(self):
        value = self.timeline()
        self.assertEqual(p.audit_causal_order("local", value)["status"], "PASS")
        value["B_restore_requested_ns"] = 21
        self.assertEqual(p.audit_causal_order("local", value)["status"], "FAIL")

    def test_local_stop_and_missing_copy_rejected(self):
        value = self.timeline()
        value["A_stop_count"] = 1
        self.assertEqual(p.audit_causal_order("local", value)["status"], "FAIL")
        value = self.timeline()
        value["B_D2H_bytes"] = 0
        self.assertEqual(p.audit_causal_order("global", value)["status"], "FAIL")

    def test_wait_requires_natural_B_finish_free_before_C(self):
        value = self.timeline()
        value.update(B_last_useful_step_ns=7, B_gpu_release_complete_ns=8, B_copy_operation_count=0)
        self.assertEqual(p.audit_causal_order("wait", value)["status"], "PASS")
        value["B_gpu_release_complete_ns"] = 12
        self.assertEqual(p.audit_causal_order("wait", value)["status"], "FAIL")

    def test_mixed_denominator_retains_failure_and_unexecuted(self):
        plan = [dict(case_id=f"{pattern}-{repeat}-{strategy}", pattern=pattern, repeat=repeat, strategy=strategy)
                for pattern in ("steady", "burst") for repeat in (1, 2, 3) for strategy in ("wait", "global", "local")]
        results = [dict(case_id=row["case_id"], status="PASS") for row in plan[:16]]
        results[3]["status"] = "NOT_COVERED"
        results[8]["status"] = "FAIL"
        report = p.audit_denominator(plan, results)
        self.assertEqual(report["status"], "PASS")  # denominator arithmetic, not experiment acceptance
        self.assertFalse(report["complete_E5_acceptance"])
        self.assertEqual(report["evidence"]["counts"], dict(PASS=14, NOT_COVERED=1, FAIL=1, UNEXECUTED=2))
        self.assertEqual(report["evidence"]["strict_eligible_triplets"], 3)
        self.assertFalse(report["evidence"]["cohort_complete"])
        results.append(dict(case_id=plan[0]["case_id"], status="PASS"))
        self.assertEqual(p.audit_denominator(plan, results)["status"], "FAIL")


if __name__ == "__main__":
    suite = unittest.defaultTestLoader.loadTestsFromTestCase(E5Primitives)
    result = unittest.TextTestRunner(verbosity=2).run(suite)
    receipt = dict(schema="e5-primitives-cpu-readiness-v1", status="PASS" if result.wasSuccessful() else "FAIL",
                   tests=result.testsRun, failures=len(result.failures), errors=len(result.errors),
                   GPU_or_WSL_executed=False, synthetic_only=True, complete_E5_acceptance=False,
                   primitive_sha256=p.hashlib.sha256(Path(p.__file__).read_bytes()).hexdigest())
    Path(__file__).with_name("e5-primitives-cpu-readiness.json").write_text(json.dumps(receipt, indent=2) + "\n")
    raise SystemExit(0 if result.wasSuccessful() else 1)

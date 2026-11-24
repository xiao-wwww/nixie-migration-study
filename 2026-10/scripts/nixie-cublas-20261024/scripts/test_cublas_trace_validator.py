"""CPU-only adversarial checks for evidence validation; no CUDA or daemon import."""
import copy
import json
from pathlib import Path
import tempfile
import unittest

from validate_cublas_trace import validate


def fixture():
    common = dict(source="sidecar", pid=101, tid=101, call_id=1,
                  symbol="cublasSgemm_v2", context="0x123000",
                  hybrid=True, context_query_success=True,
                  primary_context="0x123000", primary_context_verified=True,
                  forward_path="/venv/nvidia/cublas/lib/libcublas.so.12",
                  forward_address="0x456000")
    return [dict(common, event_type="cublas_enter", monotonic_ns=10),
            dict(common, event_type="cublas_exit", monotonic_ns=20, status=0),
            dict(event_type="quiesce_begin", source="sidecar", pid=101,
                 sequence=1, monotonic_ns=15, in_flight=1, sync_success=False),
            dict(event_type="quiesce_end", source="sidecar", pid=101,
                 sequence=1, monotonic_ns=21, in_flight=0, sync_success=True)]


class TraceValidationTests(unittest.TestCase):
    def run_case(self, events, extra="", **kwargs):
        with tempfile.TemporaryDirectory() as name:
            folder = Path(name)
            path = folder / "task.log"
            original = "\n".join(json.dumps(e) for e in events) + "\n" + extra
            path.write_text(original)
            result = validate(folder, **kwargs)
            self.assertEqual(path.read_text(), original)
            self.assertEqual([p.name for p in folder.iterdir()], ["task.log"])
            return result

    def test_drained_call_then_sync_passes_without_input_mutation(self):
        result = self.run_case(fixture(), require_quiescence=True)
        self.assertEqual(result["status"], "PASS", result)
        self.assertEqual(result["completed_calls"], 1)

    def test_missing_return_rejected(self):
        rows = fixture(); del rows[1]
        self.assertEqual(self.run_case(rows)["status"], "FAIL")

    def test_duplicate_entry_rejected(self):
        rows = fixture(); rows.append(copy.deepcopy(rows[0]))
        self.assertEqual(self.run_case(rows)["status"], "FAIL")

    def test_call_ids_are_per_pid(self):
        rows = fixture()
        for record in fixture():
            record["pid"] = 102
            if "tid" in record: record["tid"] = 102
            rows.append(record)
        self.assertEqual(self.run_case(rows)["status"], "PASS")

    def test_early_successful_sync_rejected(self):
        rows = fixture(); rows[-1]["monotonic_ns"] = 18
        self.assertEqual(self.run_case(rows)["status"], "FAIL")

    def test_sidecar_forward_recursion_rejected(self):
        rows = fixture(); rows[0]["forward_path"] = "/repo/libnixie_sidecar.so"
        self.assertEqual(self.run_case(rows)["status"], "FAIL")

    def test_missing_forward_address_rejected(self):
        rows = fixture(); del rows[0]["forward_address"]
        self.assertEqual(self.run_case(rows)["status"], "FAIL")

    def test_mismatched_host_thread_rejected(self):
        rows = fixture(); rows[1]["tid"] = 111
        self.assertEqual(self.run_case(rows)["status"], "FAIL")

    def test_secondary_host_thread_rejected(self):
        rows = fixture()
        for record in fixture()[:2]:
            record.update(tid=222, call_id=2, monotonic_ns=record["monotonic_ns"]+100)
            rows.append(record)
        self.assertEqual(self.run_case(rows)["status"], "FAIL")

    def test_missing_context_rejected(self):
        rows = fixture(); del rows[0]["context"]
        self.assertEqual(self.run_case(rows)["status"], "FAIL")

    def test_unverified_primary_context_rejected(self):
        rows = fixture(); rows[0]["primary_context_verified"] = False
        self.assertEqual(self.run_case(rows)["status"], "FAIL")

    def test_nonzero_or_boolean_success_status_rejected(self):
        for value in (15, False):
            rows = fixture(); rows[1]["status"] = value
            self.assertEqual(self.run_case(rows)["status"], "FAIL")

    def test_bad_json_not_silently_ignored(self):
        self.assertEqual(self.run_case(fixture(), extra='{"event_type":"cublas_exit"\n')["status"], "FAIL")

    def test_sync_failure_rejected(self):
        rows = fixture(); rows[-1]["sync_success"] = False
        self.assertEqual(self.run_case(rows)["status"], "FAIL")

    def test_explicit_negative_status_allowlist(self):
        rows = fixture()
        rows.append(dict(event_type="cublas_reject", source="sidecar", pid=101,
                         tid=202, monotonic_ns=30, symbol="cublasSgemm_v2", status=15))
        self.assertEqual(self.run_case(rows)["status"], "FAIL")
        self.assertEqual(self.run_case(rows, allow_reject_statuses=[15])["status"], "PASS")

    def test_empty_is_unproven(self):
        self.assertEqual(self.run_case([])["status"], "FAIL")

    def test_field_map_does_not_relax_checks(self):
        rows = fixture()
        for row in rows:
            if "symbol" in row: row["api"] = row.pop("symbol")
        self.assertEqual(self.run_case(rows, field_map={"symbol":"api"})["status"], "PASS")


if __name__ == "__main__":
    unittest.main()

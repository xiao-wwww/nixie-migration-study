"""Pure-CPU negative/positive evidence tests; never an experiment result."""
import copy
import hashlib
import json
from pathlib import Path
import e3_independent_checker as checker


def operation(action="evict", mode="local", offset=0, cycle=1, number=None):
    number = (1 if action == "evict" else 2) if number is None else number
    req = {"session_id": "cpu-fixture", "operation_id": f"cpu-fixture-{number}",
           "sequence": number, "action": action, "pause_mode": mode, "device": 0,
           "victim": {"pid": 20, "starttime_ticks": 200},
           "observer": {"pid": 10, "starttime_ticks": 100},
           "expected_bytes": 16 * checker.MIB,
           "expected_handles": [{"idx": 1, "generation": 2, "bytes": 16 * checker.MIB}],
           "observer_handles": [{"idx": 1, "generation": 3, "bytes": 8 * checker.MIB}],
           "sealed_scope": "independent-default-stream-single-submit-v1"}
    events = []
    def command(phase, t, extra=None):
        events.append(dict(event_type="bounded_transfer", phase=phase, monotonic_ns=offset+t,
                           session_id=req["session_id"], operation_id=req["operation_id"], sequence=number,
                           action=action, pause_mode=mode, victim_pid=20, observer_pid=10, device=0,
                           epoch=5, extra=extra or {}))
    def inventory(stage, t, on_gpu):
        command("inventory", t, {"stage": stage, "victim_expected_on_gpu": on_gpu,
                "observed_victim": {"identity": req["victim"], "on_gpu": req["expected_handles"] if on_gpu else [],
                                    "off_gpu": [] if on_gpu else req["expected_handles"]},
                "observed_observer": {"identity": req["observer"], "on_gpu": req["observer_handles"], "off_gpu": []}})
    command("request", 1, {"request": copy.deepcopy(req)})
    inventory("before_stop", 2, action == "evict" or mode == "control")
    command("validated", 3, {"scope": req["sealed_scope"],
            "observer_probe": {"pid": 10, "was_running": True},
            "victim_probe": {"pid": 20, "was_running": action == "evict"}})
    command("stop_begin", 10, {"target_pids": [20], "stop_epoch": 5})
    pending = action == "evict"
    ack = {"protocol_version": 1, "session_id": req["session_id"], "operation_id": req["operation_id"],
           "epoch": 5, "pid": 20, "device": 0, "action": "Disable", "was_running": pending,
           "sequence": 7+number, "active_leases": 0, "sync_success": True,
           "default_stream_pending": pending, "single_host_thread": True, "sealed_scope": req["sealed_scope"]}
    for name, t, fields in [
        ("quiesce_begin", 20, {"in_flight": 0}),
        ("quiesce_leases_drained", 21, {"active_leases": 0}),
        ("bounded_stream_query", 22, {"cuda_result": 600 if pending else 0,
          "session_id": req["session_id"], "operation_id": req["operation_id"]}),
        ("quiesce_cuda_stage", 23, {"stage": "context_synchronize", "cuda_result": 0}),
        ("quiesce_end", 24, {"in_flight": 0, "sync_success": True})]:
        events.append(dict(event_type=name, monotonic_ns=offset+t, pid=20, device=0, sequence=ack["sequence"], **fields))
    command("stop_ack", 25, {"ack": ack})
    inventory("after_stop", 27, action == "evict" or mode == "control")
    if mode != "control":
        inventory("immediately_before_copy", 29, action == "evict")
        command("copy_begin", 30, {"whole_handles": req["expected_handles"], "expected_bytes": req["expected_bytes"]})
        events.append(dict(event_type="bounded_migration_cycle", phase="begin", operation_id=req["operation_id"],
                           migration_cycle_id=cycle, monotonic_ns=offset+31))
        def move(name, t, **fields):
            events.append(dict(event_type=name, monotonic_ns=offset+t, pid=20, device=0,
                               allocation_id="1<2>", migration_cycle_id=cycle, planned_bytes=req["expected_bytes"], **fields))
        if action == "evict":
            move("shm_reserve", 35, reservation_id=1)
            source, destination = "gpu", "shm"
        else:
            move("shm_ready_acquire", 35, reservation_id=1, consumer="gpu")
            source, destination = "shm", "gpu"
        move("migration_start", 40, source=source, destination=destination)
        move("migration_end", 100, source=source, destination=destination, success=True, error=None,
             bytes=req["expected_bytes"], duration_ns=60)
        if action == "evict":
            move("shm_ready_publish", 101, reservation_id=1, producer="gpu")
            move("gpu_space_token", 102, reason="Copied", copy_success=True, released_bytes=req["expected_bytes"])
        events.append(dict(event_type="migration_workers_drained", migration_cycle_id=cycle,
                           active_workers=0, monotonic_ns=offset+104))
        events.append(dict(event_type="bounded_migration_cycle", phase="end", operation_id=req["operation_id"],
                           migration_cycle_id=cycle, success=True, monotonic_ns=offset+105))
        command("copy_end", 106, {"migration_cycle_id": cycle, "success": True})
    inventory("after_copy_or_control", 107, action == "restore" or mode == "control")
    if action == "restore":
        command("victim_resume", 108)
    response = {"status": "PASS", "session_id": req["session_id"], "operation_id": req["operation_id"],
                "sequence": number, "action": action, "pause_mode": mode, "victim_pid": 20, "observer_pid": 10,
                "held": action == "evict", "expected_handles": req["expected_handles"], "stop_acks": [ack],
                "migration_cycle_id": cycle if mode != "control" else None, "completed_monotonic_ns": offset+109}
    command("held" if action == "evict" else "complete", 110, {"response": response})
    progress = [dict(request_id=number, launch_start_ns=offset+50, launch_return_ns=offset+60, sync_end_ns=offset+70)]
    return req, events, progress


def run():
    results = []
    def test(name, observed, expected):
        assert observed == expected, (name, observed, expected)
        results.append({"name": name, "status": "PASS", "observed": observed, "expected": expected})
    request, events, progress = operation()
    def verify(rows, req=request, a=progress, intent="inflight"):
        return checker.verify_bounded_operation(rows, req, a, planned_pause=intent)[0].status
    test("complete local eviction chain", verify(events), "PASS")
    test("planned idle cannot replace actual pending query", verify(events, intent="idle"), "NOT_COVERED")
    altered = copy.deepcopy(events)
    next(e for e in altered if checker.kind(e) == "quiesce_leases_drained")["active_leases"] = 1
    test("lease still active fails", verify(altered), "FAIL")
    altered = copy.deepcopy(events)
    next(e for e in altered if checker.kind(e) == "gpu_space_token")["reason"] = "AlreadyFreed"
    test("AlreadyFreed is not a positive copy", verify(altered), "FAIL")
    altered = copy.deepcopy(events)
    next(e for e in altered if checker.kind(e) == "shm_ready_publish")["monotonic_ns"] = 90
    test("ready publication before copy end fails", verify(altered), "FAIL")
    altered = copy.deepcopy(events)
    next(e for e in altered if checker.kind(e) == "migration_end")["bytes"] -= 1
    test("partial bytes fail", verify(altered), "FAIL")
    altered = copy.deepcopy(events)
    next(e for e in altered if e.get("phase") == "inventory")["extra"]["observed_victim"]["identity"]["starttime_ticks"] = 201
    test("reused PID generation fails", verify(altered), "FAIL")
    altered = copy.deepcopy(events)
    next(e for e in altered if checker.kind(e) == "bounded_stream_query")["cuda_result"] = 1
    test("device query error fails", verify(altered), "FAIL")
    altered = copy.deepcopy(events)
    altered.append(dict(event_type="quiesce_begin", pid=10, monotonic_ns=60))
    test("local A quiescence fails", verify(altered), "FAIL")
    altered = copy.deepcopy(events)
    altered.append(next(e for e in altered if checker.kind(e) == "migration_start"))
    test("duplicate migration cannot be paired", verify(altered), "FAIL")
    test("completion alone cannot show A work inside copy", verify(events, a=[dict(request_id=1,launch_start_ns=1,launch_return_ns=60,sync_end_ns=70)]), "NOT_COVERED")
    req2, ev2, prog2 = operation("restore", offset=200, cycle=2)
    test("matching H2D consumes published generation", verify(events+ev2, req=req2, a=prog2, intent=None), "PASS")
    altered = copy.deepcopy(events+ev2)
    next(e for e in altered if checker.kind(e) == "shm_ready_acquire")["reservation_id"] = 99
    test("unpublished H2D source is missing evidence", verify(altered, req=req2, a=prog2, intent=None), "NOT_COVERED")
    req3, ev3, prog3 = operation(mode="control")
    test("control stops B without transfer", verify(ev3, req=req3, a=prog3), "PASS")
    x = 1
    for _ in range(16384):
        x = (x * 2862933555777941757 + 3037000493) & ((1 << 64) - 1)
    test("independent iterative checksum", checker.advance_checksum(1, 16384), x)
    a = [dict(request_id=0,pid=10,tag=0,iterations=128,mad_operations=16384,checksum_validated=True,
              final_checksum=x,launch_start_ns=1,launch_return_ns=2,sync_end_ns=3)]
    test("fixed A work passes", checker.verify_a_requests(a,10,tag_base=0,iterations=128)[0].status,"PASS")
    a[0]["final_checksum"] += 1
    test("A numeric mismatch fails",checker.verify_a_requests(a,10,tag_base=0,iterations=128)[0].status,"FAIL")
    records = [dict(round_id=0,phase=phase,compute_index=index,full_state_verified=True,full_output_verified=True,
                    state_sha256=["a"*64,"b"*64],output_sha256=["c"*64,"d"*64],verified_bytes=16*checker.MIB)
               for index,phase in enumerate(("before_evict","after_restore_compute"))]
    test("whole state matches reference",checker.verify_state_against_reference(records,records,expected_rounds=1,expected_bytes=16*checker.MIB).status,"PASS")
    changed=copy.deepcopy(records);changed[1]["state_sha256"][0]="e"*64
    test("restored computation state mismatch fails",checker.verify_state_against_reference(changed,records,expected_rounds=1,expected_bytes=16*checker.MIB).status,"FAIL")
    test("missing round stays missing",checker.verify_state_against_reference(records,records,expected_rounds=2).status,"NOT_COVERED")
    return {"schema":"nixie-e3-cpu-checker-test-v1","status":"PASS","tests":results,
            "checker_sha256":hashlib.sha256(Path(checker.__file__).read_bytes()).hexdigest(),
            "scope":"Synthetic CPU checks only. No GPU execution, E3 evidence or permission for E4."}


if __name__ == "__main__":
    print(json.dumps(run(),indent=2))

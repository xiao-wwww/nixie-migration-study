"""Independent, CPU-only raw-output audit of one E5 Native role reference.

This is not the Nixie migration/protocol checker. State tensors are inventoried
and their recorded digests become the deterministic reference; full tensor
payloads are not present, so their aggregate digest is not independently
recomputed. Raw logits, RNG, data-order and evaluation artifacts are verified.
No subprocess, CUDA, framework import or live-system query is performed.
"""
from __future__ import annotations

from array import array
import argparse
from collections import Counter
import hashlib
import json
import math
from pathlib import Path, PurePosixPath
import re
import struct
import sys

MIB = 1024 ** 2
NS = 10 ** 9
GPU_UUID = "GPU-0f63e836-56e0-8291-5916-408b84e513b7"
SHA = re.compile(r"^[0-9a-f]{64}$")


def digest(raw):
    return hashlib.sha256(raw).hexdigest()


def canonical(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False)


def integer(x, minimum=0):
    return type(x) is int and x >= minimum


def finite(x):
    return type(x) in (int, float) and math.isfinite(x)


def is_sha(x):
    return isinstance(x, str) and SHA.fullmatch(x) is not None


class Audit:
    def __init__(self, root):
        self.root = Path(root).resolve()
        self.errors, self.missing, self.inputs, self.details = [], [], {}, {}

    def need(self, ok, message):
        if not ok:
            self.errors.append(message)
        return bool(ok)

    def path(self, relative):
        p = PurePosixPath(str(relative).replace("\\", "/"))
        if p.is_absolute() or ".." in p.parts or ":" in str(p):
            raise ValueError("Artifact path escapes case root: " + str(relative))
        target = (self.root / Path(*p.parts)).resolve()
        if not target.is_relative_to(self.root):
            raise ValueError("Artifact symlink escapes case root")
        return target

    def raw(self, relative):
        raw = self.path(relative).read_bytes()
        self.inputs[str(relative)] = digest(raw)
        return raw

    def js(self, relative):
        return json.loads(self.raw(relative).decode("utf-8-sig"))

    def jl(self, relative):
        return [json.loads(line) for line in self.raw(relative).decode("utf-8-sig").splitlines() if line.strip()]

    def chain(self, *values, label):
        self.need(all(integer(x) for x in values) and all(a <= b for a, b in zip(values, values[1:])), "TIME_ORDER: " + label)

    def identity(self, row, design, owned, label):
        self.need(all(row.get(k) == v for k, v in dict(role=design["role"], pid=owned["pid"],
                      starttime_ticks=owned["starttime_ticks"], seed=design["seeds"][design["role"]], session_id=design["session_id"]).items()),
                  "EVENT_IDENTITY: " + label)
        self.need(integer(row.get("monotonic_ns")), "EVENT_TIME: " + label)


def audit_resources(a, design, owned, exit_allow_ns):
    hosts = a.jl("host-memory-checks.jsonl")
    samples = a.jl("resource-samples.jsonl")
    queries = a.jl("monitor/monitor-queries.jsonl")
    receipts = a.jl("monitor/persistent-probe/persistent-probe-receipts.jsonl")
    a.need(a.js("monitor/monitor-identity.json") == design["monitor_identity"], "MONITOR_IDENTITY_CHANGED")
    a.need(bool(hosts) and len(hosts) == len(samples) == len(queries), "RESOURCE_DENOMINATOR")
    ledger = {}
    for i, row in enumerate(hosts):
        nonce, response = row["request"]["nonce"], row["response"]
        a.need(nonce not in ledger and response.get("nonce") == nonce, "HOST_NONCE_REUSED_OR_MISMATCH")
        ledger[nonce] = row
        start, end = row["start_monotonic_ns"], row["finish_monotonic_ns"]
        a.chain(start, row["request_published_monotonic_ns"], row["response_received_monotonic_ns"], end, label="host nonce")
        a.need(0 <= end-start <= 3*NS and row["deadline_monotonic_ns"] == start+3*NS and row["roundtrip_ns"] == end-start, "STALE_HOST_NONCE")
        minimum = 4096*MIB if i == 0 else 1024*MIB
        a.need(row.get("status") == "PASS" and not response.get("error") and not row.get("mismatched_response_nonces")
               and row["minimum_bytes"] >= minimum and row["available_bytes"] == response["available_bytes"] >= row["minimum_bytes"], "HOST_RESOURCE_FLOOR_OR_ERROR")
        a.need(0 <= response["available_bytes"] <= response["total_bytes"] and integer(response["monitor_pid"], 1), "HOST_RESOURCE_SCHEMA")
    a.need(bool(receipts) and receipts[0].get("operation") == "startup" and receipts[-1].get("operation") == "shutdown", "PERSISTENT_MONITOR_LIFECYCLE")
    observations = [r["observation"] for r in receipts]
    a.need(all(r.get("success") is True for r in receipts), "PERSISTENT_MONITOR_FAILED")
    a.need(len({r["session"] for r in observations}) == 1 and len({r["probe_pid"] for r in observations}) == 1, "PERSISTENT_MONITOR_IDENTITY_CHANGED")
    a.need([r["seq"] for r in observations] == list(range(len(observations))), "PERSISTENT_MONITOR_SEQUENCE_GAP")
    a.need(len({r["nonce"] for r in observations}) == len(observations), "PERSISTENT_MONITOR_NONCE_REUSED")
    for row in observations:
        a.need(row["status"] == "OK" and row["errors"] == [] and row["gpu_uuid"] == GPU_UUID and row["gpu_index"] == 0, "NVML_ERROR_OR_WRONG_GPU")
        a.chain(row["parent_start_ns"], row["query_start_ns"], row["query_end_ns"], row["parent_end_ns"], label="NVML query")
        a.need(0 <= row["parent_end_ns"]-row["parent_start_ns"] <= 3*NS and all(c.get("nvml_result") == 0 for c in row["calls"]), "NVML_STALE_OR_API_FAILURE")
    memory = [r for r in observations if r["kind"] == "memory"]
    a.need(len(memory) == len(samples), "NVML_MEMORY_DENOMINATOR")
    minima = {"windows": [], "wsl": [], "gpu": []}
    for i, (row, query) in enumerate(zip(samples, queries)):
        host, res = row["windows"], row["resources"]
        mon = res["monitor"]
        a.need(row.get("status") == "PASS" and ledger.get(host["request"]["nonce"]) == host, "RESOURCE_ROW_FAILED_OR_HOST_MISMATCH")
        a.need(query.get("success") is True and query["observation"] == res, "RESOURCE_MONITOR_LEDGER_MISMATCH")
        a.need(i < len(memory) and all(mon.get(k) == v for k, v in memory[i].items()), "NVML_RECEIPT_MISMATCH")
        a.chain(row["start_ns"], host["start_monotonic_ns"], host["finish_monotonic_ns"], query["begin_ns"],
                mon["ram_query_start_ns"], mon["ram_query_end_ns"], mon["query_start_ns"],
                mon["memory_query_start_ns"], mon["memory_query_end_ns"], mon["query_end_ns"], query["end_ns"], row["end_ns"], label="resource query phases")
        a.need(query["end_ns"]-query["begin_ns"] <= 3*NS, "RESOURCE_COMBINED_QUERY_STALE")
        if i:
            a.need(0 <= row["start_ns"]-samples[i-1]["end_ns"] <= 3*NS, "RESOURCE_SAMPLING_GAP")
        a.need(res["mem_available_bytes"] >= 1536*MIB and res["gpu_free_bytes"] == mon["free_bytes"] >= 1024*MIB, "WSL_GPU_RESOURCE_FLOOR")
        a.need(mon["gpu_floor_bytes"] == 1024*MIB and mon["ram_floor_bytes"] == 1536*MIB, "MONITOR_FLOORS_CHANGED")
        if row.get("ownership_scope") == "resource_only_after_authorized_exit":
            a.need(row["start_ns"] >= exit_allow_ns, "IDENTITY_CHECK_DISABLED_BEFORE_EXIT_RELEASE")
        else:
            a.need(row.get("ownership_scope") == "strict_live_native_process", "UNKNOWN_OWNERSHIP_SCOPE")
            if "worker_identity" in row:
                a.need(row["worker_identity"] == owned, "RESOURCE_WORKER_IDENTITY_CHANGED")
        for key, val in (("windows", host["available_bytes"]), ("wsl", res["mem_available_bytes"]), ("gpu", res["gpu_free_bytes"])):
            minima[key].append(val)
    a.need(samples[0]["phase"] == "fresh_native_start" and samples[-1]["phase"] == "after_native_exit", "RESOURCE_LIFECYCLE_BOUNDARIES")
    a.need(any(s["phase"] == "certified_finish_barrier" and s.get("worker_identity") == owned for s in samples), "NO_LIVE_FINISH_IDENTITY_CHECK")
    a.details["resources"] = dict(sample_count=len(samples), minima_bytes={k:min(v) if v else None for k,v in minima.items()}, persistent_monitor_session=observations[0]["session"])


def audit_A(a, design, result, profile, epoch, event_check):
    rows = a.jl("A/requests.jsonl")
    a.need(len(rows) == 48 and [r["request_id"] for r in rows] == list(range(48)), "A_REQUEST_DENOMINATOR")
    previous_done, vocabulary = epoch, set()
    emitted_lateness, responses = [], []
    for i, row in enumerate(rows):
        event_check(row, "A request")
        a.need(a.js(f"A/request-{i:04d}.json") == row, "A_REQUEST_DUPLICATE_ARTIFACT_MISMATCH")
        arrival = a.js(f"arrivals/{i:04d}.json")
        offset = i*NS if design["A"]["arrival"] == "steady" else (i//4)*4*NS
        a.need(arrival["session_id"] == design["session_id"] and arrival["request_id"] == i and arrival["prompt_id"] == i%4
               and arrival["scheduled_ns"] == epoch+offset and row["scheduled_ns"] == arrival["scheduled_ns"] and row["emitted_ns"] == arrival["emitted_ns"], "A_FROZEN_ARRIVAL_CHANGED")
        a.chain(row["scheduled_ns"], row["emitted_ns"], row["visible_ns"], row["service_start_ns"], row["done_ns"], row["monotonic_ns"], label="A service")
        a.need(previous_done <= row["service_start_ns"] and row["input_token_ids"] == profile["input_token_ids"][i%4], "A_REQUEST_ORDER_OR_INPUT_CHANGED")
        a.need(row["prompt_id"] == i%4 and row["output_tokens"] == 16 and len(row["token_records"]) == 16, "A_TOKEN_DENOMINATOR")
        raw = a.raw(row["raw_logits_file"])
        a.need(row["raw_logits_file"] == f"A/logits/request-{i:04d}.bin" and len(raw) == row["raw_logits_bytes"]
               and digest(raw) == row["raw_logits_sha256"], "A_RAW_LOGITS_FILE_HASH")
        offset, tokens, previous = 0, [], row["service_start_ns"]
        for j, token in enumerate(row["token_records"]):
            event_check(token, "A token")
            shape = token["shape"]
            a.need(token["request_id"] == i and token["token_index"] == j and token["dtype"] == "float32"
                   and isinstance(shape, list) and len(shape) == 2 and shape[0] == 1 and integer(shape[1], 2), "A_LOGIT_SCHEMA")
            vocabulary.add(shape[-1])
            a.need(token["raw_file"] == row["raw_logits_file"] and token["raw_offset"] == offset and token["raw_bytes"] == 4*shape[-1], "A_LOGIT_BYTE_COVERAGE")
            payload = raw[offset:offset+token["raw_bytes"]]
            a.need(len(payload) == token["raw_bytes"] and digest(payload) == token["full_logits_sha256"], "A_TOKEN_RAW_HASH")
            values = array("f"); values.frombytes(payload)
            if sys.byteorder != "little": values.byteswap()
            a.need(all(math.isfinite(v) for v in values), "A_NONFINITE_LOGIT")
            maximum = max(range(len(values)), key=values.__getitem__)
            a.need(token["token_id"] == maximum, "A_TOKEN_NOT_RAW_GREEDY_ARGMAX")
            tokens.append(maximum); offset += len(payload)
            a.chain(previous, token["forward_start_ns"], token["forward_return_ns"], token["token_end_ns"],
                    token["output_verify_start_ns"], token["output_verify_end_ns"], token["monotonic_ns"], label="A token")
            previous = token["monotonic_ns"]
        a.need(offset == len(raw) and tokens == row["generated_token_ids"], "A_RAW_OUTPUT_NOT_FULLY_COVERED")
        a.chain(previous, row["done_ns"], label="A validation included in completion")
        expected = dict(ttft_verified_ms=(row["token_records"][0]["output_verify_end_ns"]-row["scheduled_ns"])/1e6,
                        tpot_verified_ms=(row["token_records"][-1]["output_verify_end_ns"]-row["token_records"][0]["output_verify_end_ns"])/15e6,
                        e2e_ms=(row["done_ns"]-row["scheduled_ns"])/1e6, queue_ms=(row["service_start_ns"]-row["scheduled_ns"])/1e6)
        a.need(all(finite(row.get(k)) and math.isclose(row[k], v, rel_tol=0, abs_tol=1e-9) for k,v in expected.items()), "A_REPORTED_TIMING_DIFFERS")
        previous_done = row["done_ns"]; emitted_lateness.append(row["emitted_ns"]-row["scheduled_ns"]); responses.append(expected["e2e_ms"])
    a.need(len(vocabulary) == 1 and result["completed_requests"] == 48 and result["tokens_per_request"] == 16
           and result["output_validation_in_service"] is True and result["compute_end_ns"] >= previous_done, "A_COMPLETION_SUMMARY")
    a.details["A"] = dict(requests=48, tokens=48*16, vocabulary_sizes=sorted(vocabulary), all_raw_logits_finite=True,
                          response_ms=responses, emission_lateness_ns=emitted_lateness,
                          scope="Exact raw output consistency; no external language-model oracle or stable P95/P99 claim")


def shapes(width):
    return {"0.weight":[width,784], "0.bias":[width], "2.weight":[width,width], "2.bias":[width], "4.weight":[10,width], "4.bias":[10]}


def audit_checkpoint(a, role, phase, steps, width, order_sha, event_check):
    value = a.js(f"{role}/{phase}.checkpoint.json"); event_check(value, phase+" checkpoint")
    a.need(value["phase"] == phase and value["completed_steps"] == steps and value["data_cursor"] == (steps*128)%60000
           and value["data_order_sha256"] == order_sha, "CHECKPOINT_STEP_OR_CURSOR")
    a.chain(value["verification_start_ns"], value["verification_end_ns"], value["monotonic_ns"], label="checkpoint")
    model_shapes = shapes(width); expected = {"model."+k:v for k,v in model_shapes.items()}
    if steps:
        for index, (key, shape) in enumerate(model_shapes.items()):
            expected["gradient."+key] = shape
            for name in ("exp_avg", "exp_avg_sq"):
                expected[f"optimizer.state.{index}.{name}"] = shape
            expected[f"optimizer.state.{index}.step"] = []
    rows = value["tensors"]; inventory = {r["name"]:r for r in rows}
    a.need(len(rows) == len(inventory) and set(inventory) == set(expected), "CHECKPOINT_COMPLETE_MODEL_ADAM_GRAD_INVENTORY")
    for name, shape in expected.items():
        if name not in inventory: continue
        row = inventory[name]; size = 4*math.prod(shape)
        a.need(row["shape"] == shape and row["dtype"] == "torch.float32" and row["bytes"] == size and is_sha(row["sha256"]), "CHECKPOINT_TENSOR_SHAPE_BYTES_HASH: "+name)
        a.need(row["device"] == ("cpu" if name.endswith(".step") else "cuda:0"), "CHECKPOINT_TENSOR_DEVICE: "+name)
        if name.endswith(".step"):
            a.need(row["sha256"] == digest(struct.pack("<f", steps)), "ADAM_STEP_COUNTER_DIGEST")
    scalars = {r["name"]:(r["type"],r["value_repr"]) for r in value["scalar_state"]}
    a.need(len(scalars) == len(value["scalar_state"]), "DUPLICATE_STATE_SCALAR")
    for name, expected_value in {"lr":("float","0.001"),"betas.0":("float","0.9"),"betas.1":("float","0.999"),
                                 "eps":("float","1e-08"),"weight_decay":("int","0"),"amsgrad":("bool","False"),"foreach":("bool","False")}.items():
        a.need(scalars.get("optimizer.param_groups.0."+name) == expected_value, "OPTIMIZER_HYPERPARAMETER: "+name)
    for i in range(6):
        a.need(scalars.get(f"optimizer.param_groups.0.params.{i}") == ("int", str(i)), "OPTIMIZER_PARAMETER_BINDING")
    if not steps:
        a.need(all(scalars.get("gradient."+k) == ("NoneType","None") for k in model_shapes), "INITIAL_GRADIENT_STATE")
    a.need(is_sha(value["model_optimizer_sha256"]) and is_sha(value["gradient_sha256"]), "CHECKPOINT_AGGREGATE_DIGEST_SCHEMA")
    for name in ("cpu", "cuda"):
        record = value["rng"][name]; raw = a.raw(record["file"])
        a.need(record["file"] == f"{role}/{phase}.{name}-rng.bin" and len(raw) == record["bytes"] > 0 and digest(raw) == record["sha256"], "RAW_RNG_DIGEST")
    return value


def audit_training(a, design, result, profile, epoch, event_check):
    role, training = design["role"], design["training"]
    width = training["width"]; steps = a.jl(f"{role}/steps.jsonl"); losses = a.js(f"{role}/losses.json")
    a.need(len(steps) == len(losses) == 64 and [r["step"] for r in steps] == list(range(1,65)), "TRAINING_64_TOTAL_STEP_DENOMINATOR")
    raw_order = a.raw(f"{role}/data-order.bin"); order = array("q"); order.frombytes(raw_order)
    if sys.byteorder != "little": order.byteswap()
    order_sha = digest(raw_order)
    a.need(len(order) == 60000 and set(order) == set(range(60000)) and profile["data_order_sha256"] == order_sha, "RAW_DATA_ORDER_PERMUTATION")
    a.need(profile["data_order_file"] == "data-order.bin" and profile["data_order_bytes"] == len(raw_order)
           and result["data_order_file"] == f"{role}/data-order.bin" and result["data_order_bytes"] == len(raw_order)
           and result["data_order_sha256"] == order_sha, "RAW_DATA_ORDER_PROFILE_BINDING")
    previous = 0
    for i, row in enumerate(steps):
        event_check(row, "optimizer step")
        a.need(row["samples"] == (i+1)*128 and finite(row["loss"]) and row["loss"] >= 0 and row["loss"] == losses[i], "TRAINING_LOSS_OR_SAMPLES")
        index_bytes = b"".join(struct.pack("<q", order[(i*128+j)%60000]) for j in range(128))
        a.need(digest(index_bytes) == row["batch_indices_sha256"] and is_sha(row["batch_input_sha256"]) and is_sha(row["batch_target_sha256"]), "TRAINING_INPUT_DIGEST_OR_ORDER")
        a.chain(previous, row["step_start_ns"], row["step_end_ns"], row["completed_ns"], row["monotonic_ns"], label="optimizer step")
        a.need(row["step_end_ns"] == row["completed_ns"], "STEP_COMPLETION_DISAGREES")
        a.need(row["current_stream"] == row["default_stream"] and integer(row["application_thread"],1), "TRAINING_SUBMISSION_THREAD_STREAM")
        previous = row["monotonic_ns"]
    a.need(len({r["application_thread"] for r in steps}) == 1, "TRAINING_APPLICATION_SUBMITTER_CHANGED")
    a.need([r["step"] for r in steps if r["completed_ns"] < epoch] == ([1] if role == "B" else []), "PRE_EPOCH_STEP_COUNT")
    initial = audit_checkpoint(a, role, "initial", 0, width, order_sha, event_check)
    final = audit_checkpoint(a, role, "final", 64, width, order_sha, event_check)
    a.chain(initial["monotonic_ns"], steps[0]["step_start_ns"], label="initial state before training")
    a.need(initial["model_optimizer_sha256"] != final["model_optimizer_sha256"] and result["initial_state_sha256"] == initial["model_optimizer_sha256"]
           and result["final_state_sha256"] == final["model_optimizer_sha256"] and result["final_gradient_sha256"] == final["gradient_sha256"], "FINAL_INITIAL_STATE_SUMMARY")
    if role == "B":
        pre = audit_checkpoint(a, role, "pre-epoch", 1, width, order_sha, event_check)
        post = audit_checkpoint(a, role, "post-release-before-compute", 1, width, order_sha, event_check)
        keys = ("model_optimizer_sha256","gradient_sha256","data_order_sha256","data_cursor","tensors","scalar_state")
        a.need(all(pre[k] == post[k] for k in keys) and all(pre["rng"][k]["sha256"] == post["rng"][k]["sha256"] for k in ("cpu","cuda")), "B_CHECKPOINT_CHANGED_WHILE_HELD")
        hold_begin, hold_end = a.js("B/host-hold-begin.json"), a.js("B/host-hold-end.json")
        event_check(hold_begin,"B hold begin"); event_check(hold_end,"B hold end")
        permit = a.js("B.work-allow.json")
        a.need(hold_end["permission"] == permit and permit["allow"] is True and permit["role"] == "B" and permit["session_id"] == design["session_id"], "B_RELEASE_PERMISSION")
        a.chain(steps[0]["monotonic_ns"], pre["verification_start_ns"], pre["monotonic_ns"], hold_begin["host_hold_begin_ns"],
                epoch, permit["monotonic_ns"], hold_end["host_hold_end_ns"], post["verification_start_ns"], post["monotonic_ns"], steps[1]["step_start_ns"], label="B 1+63 checkpoint lifecycle")
        a.need(result["host_hold_begin_ns"] == hold_begin["host_hold_begin_ns"] and result["host_hold_end_ns"] == hold_end["host_hold_end_ns"], "B_HOLD_SUMMARY")
    count = training["evaluation_samples"]
    pred_raw, target_raw = a.raw(f"{role}/eval-predictions.bin"), a.raw(f"{role}/eval-targets.bin")
    preds = [v[0] for v in struct.iter_unpack("<q", pred_raw)]; targets = [v[0] for v in struct.iter_unpack("<q", target_raw)]
    a.need(len(preds) == len(targets) == count and all(0 <= v < 10 for v in preds+targets), "EVAL_RAW_CLASS_OR_DENOMINATOR")
    correct = sum(p == t for p,t in zip(preds,targets))
    a.need(digest(pred_raw) == result["eval_predictions_sha256"] and digest(target_raw) == result["eval_targets_sha256"]
           and result["test_accuracy"] == correct/count, "EVAL_RAW_ACCURACY_OR_DIGEST")
    a.need(profile["eval_targets_file"] == "eval-targets.bin" and profile["eval_targets_bytes"] == len(target_raw)
           and profile["eval_targets_sha256"] == digest(target_raw)
           and result["eval_targets_file"] == f"{role}/eval-targets.bin" and result["eval_targets_bytes"] == len(target_raw)
           and result["eval_predictions_file"] == f"{role}/eval-predictions.bin" and result["eval_predictions_bytes"] == len(pred_raw), "EVAL_RAW_PROFILE_BINDING")
    a.need(result["loss_sha256"] == digest(json.dumps(losses).encode()) and result["steps"] == 64 and result["effective_samples"] == 8192
           and result["batch"] == 128 and result["width"] == width and result["pre_epoch_steps"] == (1 if role=="B" else 0)
           and result["post_release_steps"] == (63 if role=="B" else 64), "TRAINING_RESULT_WORKLOAD_BINDING")
    a.chain(steps[-1]["monotonic_ns"], result["compute_end_ns"], result["validation_begin_ns"], final["verification_start_ns"],
            final["monotonic_ns"], result["validation_end_ns"], label="training compute and validation completion")
    first = a.js(f"{role}/first-step-ready.json"); event_check(first,"first Adam state ready")
    a.need(first["completed_steps"] == 1, "FIRST_FULL_ADAM_STATE_COUNT")
    a.chain(steps[0]["monotonic_ns"], first["monotonic_ns"], steps[1]["step_start_ns"], label="first Adam ready")
    a.details["training"] = dict(total_steps=64, pre_epoch_steps=1 if role=="B" else 0, losses=losses,
        evaluation_correct=correct,evaluation_samples=count,accuracy=correct/count,final_tensor_count=len(final["tensors"]),
        raw_state_tensor_payloads_available=False, raw_dataset_payloads_available=False,
        state_scope="Complete expected model/Adam/gradient tensor inventory, scalar state and digests; raw RNG/order/eval verified. Tensor hashes become reference, not independently recomputed tensor payloads")


def audit_case(root, expected_scripts=None):
    a = Audit(root)
    role = None
    try:
        design, completion, launch = a.js("design.json"), a.js("completion.json"), a.js("launch.json")
        role = design["role"]; owned = launch["identity"]; folder = role+"/"
        a.need(design["schema"] == "e5-native-reference-v1" and role in ("A","B","C") and design["backend"] == "native"
               and design["cohort"] == "correctness_instrumented_v1", "UNKNOWN_NATIVE_DESIGN")
        repeat = design["repeat"]
        a.need(repeat in (1,2,3) and design["seeds"] == dict(A=19+repeat,B=19+repeat,C=119+repeat), "FROZEN_NATIVE_SEEDS")
        a.need(design["training"]["width"] in (1024,2048,4096,6144,8192) and all(design["training"][k] == v for k,v in
               dict(batch=128,steps=64,B_warmup_steps=1,hash_chunk_mib=8,evaluation_samples=2048).items()), "NATIVE_TRAINING_PROFILE")
        a.need(design["A"]["requests"] == 48 and design["A"]["tokens_per_request"] == 16 and design["A"]["arrival"] in ("steady","burst"), "NATIVE_A_PROFILE")
        a.need(design["A"]["arrival_offsets_ns"] == [i*NS if design["A"]["arrival"]=="steady" else (i//4)*4*NS for i in range(48)], "DESIGN_ARRIVAL_OFFSETS")
        a.need(design["floors"] == dict(windows_start=4096*MIB,windows_runtime=1024*MIB,wsl=1536*MIB,gpu=1024*MIB), "DESIGN_RESOURCE_FLOORS")
        a.need(completion["status"] == "PASS_EXECUTION_PENDING_INDEPENDENT_AUDIT" and completion["exit_code"] == 0
               and completion["worker_identity"] == owned and completion["role"] == role and completion["seed"] == design["seeds"][role], "NATIVE_EXECUTION_OR_REAL_EXIT_FAILED")
        a.need(integer(owned["pid"],1) and owned["pgid"] == owned["pid"] and integer(owned["starttime_ticks"],1), "NATIVE_PROCESS_IDENTITY")
        clean = completion["cleanup"]
        a.need(clean.get("status") == "PASS" and clean.get("worker_exited") is True and clean.get("owned_process_remaining") is False
               and clean.get("no_daemon_started") is True and not clean.get("cancelled"), "NATIVE_CLEANUP")
        a.need(completion.get("design_sha256") == a.inputs["design.json"], "DESIGN_HASH_NOT_BOUND_AT_COMPLETION")
        script_names = design["script_files"]
        a.need(script_names==dict(worker="e5_app_worker_v3.py",controller="e5_native_case_v3.py",host_guard_helper="bounded_e1_v3.py"),"EXPLICIT_V3_SCRIPT_NAMES")
        for key,name in script_names.items():
            a.need(digest(a.raw("scripts-snapshot/"+name)) == design["script_sha256"][key], "SNAPSHOT_HASH: "+key)
        if expected_scripts is None:
            a.missing.append("EXTERNAL_FROZEN_WORKER_AND_CONTROLLER_HASHES_REQUIRED")
        else:
            a.need(all(is_sha(expected_scripts.get(k)) and expected_scripts[k] == design["script_sha256"][k] for k in ("worker","controller")), "EXTERNAL_SCRIPT_FREEZE_MISMATCH")
        monitor_files = dict(helper_sha256="nvml_persistent_probe.py", helper_v1_dependency_sha256="nvml_memory_probe.py",
                             sampler_sha256="sampler.py", original_launcher_sha256="launcher.py",integration_sha256="monitor_cohort_v2.py")
        for key,name in monitor_files.items():
            a.need(digest(a.raw("scripts-snapshot/"+name)) == design["monitor_identity"][key], "MONITOR_SNAPSHOT_HASH: "+name)
        a.need(set(design["helper_sha256"]) == set(monitor_files.values()) | {"bounded_e1_v3.py"}, "HELPER_SNAPSHOT_SET")
        for name, expected_hash in design["helper_sha256"].items():
            a.need(a.inputs["scripts-snapshot/"+name] == expected_hash, "HELPER_DESIGN_HASH: "+name)
        a.need(launch["environment"].get("LD_PRELOAD") in (None, "") and launch.get("env_nixie_keys") == []
               and launch["environment"].get("CUBLAS_WORKSPACE_CONFIG") == ":4096:8", "NATIVE_ENV_NOT_CLEAN")
        argv = launch["argv"]
        a.need("--backend" in argv and argv[argv.index("--backend")+1] == "native" and argv[argv.index("--role")+1] == role
               and PurePosixPath(argv[3]).name == script_names["worker"], "NATIVE_LAUNCH_ARGV")
        log_events = []
        for line in a.raw(role+".log").decode("utf-8",errors="replace").splitlines():
            if line.startswith("{"): log_events.append(json.loads(line))
        log_index = Counter(canonical(r) for r in log_events)
        for row in log_events: a.identity(row,design,owned,"worker log")
        def event_check(row, label):
            a.identity(row,design,owned,label)
            a.need(log_index[canonical(row)] == 1, "RAW_EVENT_MISSING_OR_DUPLICATE: "+label)
        cpu, ready, first, admitted, cuda = [a.js(folder+n) for n in ("cpu-ready.json","ready.json","first-cuda.json","gpu-admission-observed.json","cuda-identity.json")]
        finish, result, computation, release = [a.js(folder+n) for n in ("finish-ready.json","result.json","computation-result.json","gpu-release-candidate.json")]
        for label,row in (("cpu ready",cpu),("ready",ready),("first CUDA",first),("admitted",admitted),("cuda identity",cuda),("finish",finish),("release",release)):
            event_check(row,label)
        gpu_permit, exit_permit, go = a.js(role+".gpu-allow.json"), a.js(role+".exit-allow.json"), a.js("measure-go.json")
        for label,row in (("GPU",gpu_permit),("exit",exit_permit)):
            a.need(row["role"] == role and row["session_id"] == design["session_id"] and row["allow"] is True, "PERMISSION_IDENTITY: "+label)
        a.need(admitted["permission"] == gpu_permit and cpu["cuda_initialized"] is False and cpu["application_cuda_api_calls"] == 0, "GPU_ADMISSION_CPU_PRELOAD")
        a.chain(cpu["monotonic_ns"],gpu_permit["monotonic_ns"],admitted["admission_ns"],admitted["monotonic_ns"],
                first["call_start_ns"],first["call_end_ns"],first["monotonic_ns"],cuda["monotonic_ns"],ready["monotonic_ns"],label="first CUDA after admission")
        epoch=go["epoch_ns"]
        a.need(go["session_id"] == design["session_id"] and completion["epoch_ns"] == epoch, "COMMON_EPOCH_BINDING")
        if role == "C":
            arrival, observed = a.js("C-arrival.json"), a.js("C/arrival-observed.json"); event_check(observed,"C arrival")
            a.need(arrival["session_id"] == design["session_id"] and arrival["scheduled_ns"] == epoch and observed["arrival"] == arrival, "C_FIXED_ARRIVAL")
            a.chain(cpu["monotonic_ns"],epoch,arrival["emitted_ns"],observed["observed_ns"],admitted["admission_ns"],first["call_start_ns"],label="C no application CUDA before arrival")
            a.need(gpu_permit["monotonic_ns"] >= arrival["emitted_ns"], "C_PREARRIVAL_GPU_PERMISSION")
        else:
            a.need(ready["monotonic_ns"] < epoch, "A_B_NOT_READY_BEFORE_EPOCH")
        profile = a.js(folder+"numerical-profile.json")
        phash = a.inputs[folder+"numerical-profile.json"]
        a.need(cpu["numerical_profile_sha256"] == result["numerical_profile_sha256"] == computation["numerical_profile_sha256"] == phash
               and profile["role"] == role and profile["seed"] == design["seeds"][role] and profile["cohort"] == design["cohort"], "NUMERICAL_PROFILE_BINDING")
        a.need(profile["dtype"] == "torch.float32" and profile["deterministic_algorithms"] is True and profile["tf32"] is False, "NUMERICAL_FLAGS")
        if role == "A":
            a.need(profile["requests"] == 48 and profile["tokens_per_request"] == 16 and profile["decode"] == "greedy_argmax"
                   and profile["use_cache"] is True and profile["attention"] == "eager" and len(profile["input_token_ids"]) == 4
                   and all(0 < len(v) <= 64 and all(integer(n) for n in v) for v in profile["input_token_ids"]), "A_NUMERICAL_PROFILE")
        else:
            a.need(all(profile[k] == v for k,v in dict(width=design["training"]["width"],batch=128,total_optimizer_steps=64,
                       pre_epoch_steps=1 if role=="B" else 0,evaluation_samples=2048,data_order_seed=design["seeds"][role]+1000).items())
                   and profile["gradient_storage"] == "zero_grad(set_to_none=False)" and profile["loss"] == "cross_entropy"
                   and profile["optimizer"] == dict(name="Adam",lr=.001,betas=[.9,.999],eps=1e-8,weight_decay=0,amsgrad=False,foreach=False), "TRAINING_NUMERICAL_PROFILE")
        asset_key = "model_manifest_sha256" if role=="A" else "data_manifest_sha256"
        a.need(profile["assets"][asset_key] == cpu["assets"][asset_key] == design["assets"][asset_key], "ASSET_MANIFEST_BINDING")
        a.need(finish["result"] == computation and all(result.get(k) == v for k,v in computation.items())
               and completion["computation_result_sha256"] == a.inputs[folder+"computation-result.json"]
               and completion["final_result_sha256"] == a.inputs[folder+"result.json"], "RESULT_ARTIFACT_BINDING")
        a.need(result["status"] == "PASS" and result["pid"] == owned["pid"] and result["starttime_ticks"] == owned["starttime_ticks"] and result["session_id"] == design["session_id"], "RESULT_IDENTITY")
        exit_receipt = a.js("exit-receipt.json")
        a.need(exit_receipt["session_id"] == design["session_id"] and exit_receipt["role"] == role and exit_receipt["identity"] == owned
               and exit_receipt["exit_code"] == 0 and all(exit_receipt[k] == completion[k] for k in ("child_exit_observed_ns","child_reaped_observed_ns")), "EXIT_RECEIPT_IDENTITY_OR_RESULT")
        a.chain(result["compute_end_ns"],finish["monotonic_ns"],exit_permit["monotonic_ns"],release["release_begin_ns"],
                release["release_end_ns"],release["monotonic_ns"],result["result_written_ns"],completion["child_exit_observed_ns"],
                completion["child_reaped_observed_ns"],exit_receipt["monotonic_ns"],label="finish release actual exit")
        a.need(result["release_candidate_ns"] == release["monotonic_ns"], "RELEASE_SUMMARY_TIME")
        a.need(sum(r.get("event") == "worker_return" and r.get("status") == "PASS" for r in log_events) == 1, "WORKER_RETURN_MISSING")
        audit_resources(a,design,owned,exit_permit["monotonic_ns"])
        if role == "A": audit_A(a,design,result,profile,epoch,event_check)
        else: audit_training(a,design,result,profile,epoch,event_check)
        a.details["numerical_profile_sha256"] = phash
        a.details["no_C_early_GPU_scope"] = "Frozen Native worker control flow plus raw application events; not a complete hidden-library CUDA trace"
    except (OSError,ValueError,KeyError,TypeError,IndexError,OverflowError,struct.error) as exc:
        a.errors.append("MISSING_OR_MALFORMED_RAW_ARTIFACT: "+repr(exc))
    status = "FAIL" if a.errors else "NOT_COVERED" if a.missing else "PASS"
    return dict(schema="e5-native-independent-audit-v3",status=status,reference_eligible=status=="PASS",role=role,
                errors=a.errors,missing=a.missing,details=a.details,inputs_sha256=a.inputs,
                checker_sha256=digest(Path(__file__).read_bytes()),scope="Native numerical reference eligibility only; no E5 migration/core/formal-performance acceptance")


if __name__ == "__main__":
    p=argparse.ArgumentParser(description=__doc__); p.add_argument("root",type=Path)
    p.add_argument("--worker-sha256",required=True); p.add_argument("--controller-sha256",required=True); p.add_argument("--output",type=Path,required=True)
    args=p.parse_args(); report=audit_case(args.root,dict(worker=args.worker_sha256,controller=args.controller_sha256))
    args.output.write_text(json.dumps(report,indent=2,ensure_ascii=False,allow_nan=False)+"\n",encoding="utf-8")
    print(json.dumps({k:report[k] for k in ("status","reference_eligible","role","errors","missing")},ensure_ascii=False))
    raise SystemExit(0 if report["status"]=="PASS" else 1)

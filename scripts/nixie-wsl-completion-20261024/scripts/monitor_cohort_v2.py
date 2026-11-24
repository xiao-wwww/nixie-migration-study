"""Explicit persistent NVML monitor cohort; no change to earlier frozen providers."""
from contextlib import contextmanager
import json
from pathlib import Path
import time
import launcher as h
from monitor_cohort import sha
import nvml_persistent_probe as probe

def identity():
    return dict(cohort='PERSISTENT_NVML_V2',provider='ctypes_nvml_persistent_isolated',
        helper_sha256=sha(h.SCRIPTS/'nvml_persistent_probe.py'),
        helper_v1_dependency_sha256=sha(h.SCRIPTS/'nvml_memory_probe.py'),timeout_seconds=3.0,
        gpu_floor_bytes=1024*h.MIB,ram_floor_bytes=1536*h.MIB,
        sampler_sha256=sha(h.SCRIPTS/'sampler.py'),original_launcher_sha256=sha(h.SCRIPTS/'launcher.py'),
        integration_sha256=sha(Path(__file__)),
        observation_sampler='Unchanged nvidia-smi/status descriptive sampler. Only fresh sequenced direct-NVML response admits work.',
        interpretation='New monitor cohort, never pooled with earlier timings. Preinitialized read-only NVML process; each request freshly queries memory with original 3s deadline and floors. Unknown poisons session; no retry or stale fallback.')

@contextmanager
def installed(identity_log_dir):
    folder=Path(identity_log_dir);folder.mkdir(parents=True,exist_ok=True)
    original_resources=h.resources;original_save=h.save_json;ident=identity()
    with (folder/'monitor-queries.jsonl').open('x',buffering=1) as log:
        with (folder/'monitor-identity.json').open('x') as stream:json.dump(ident,stream,indent=2)
        def resources():
            begin=time.monotonic_ns()
            try:
                result=probe.resources(env=h.ENV)
                log.write(json.dumps(dict(success=True,begin_ns=begin,end_ns=time.monotonic_ns(),observation=result))+'\n')
                if time.monotonic_ns()-begin>3_000_000_000:
                    raise probe.ProbeError('resource_receipt_write_stale',result)
                return result
            except BaseException as exc:
                log.write(json.dumps(dict(success=False,begin_ns=begin,end_ns=time.monotonic_ns(),error=repr(exc),receipt=getattr(exc,'receipt',None)))+'\n')
                raise
        def save(path,data):
            path=Path(path)
            if path.name=='metadata.json' and path.parent.parent.name in ('capacity-runs','mixed-capacity-runs'):
                data=dict(data,monitor_identity=ident,monitor_query_log=str(folder/'monitor-queries.jsonl'))
                original_save(path.parent/'monitor-identity.json',ident)
            original_save(path,data)
        with probe.persistent(folder/'persistent-probe',env=h.ENV):
            h.resources=resources;h.save_json=save
            try:yield ident
            finally:h.resources=original_resources;h.save_json=original_save

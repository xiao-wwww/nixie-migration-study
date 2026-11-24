"""Explicit new monitoring cohort. Original launcher/sampler stay byte-identical."""
from contextlib import contextmanager
import hashlib
import json
from pathlib import Path
import time
import launcher as h
import nvml_memory_probe as probe

def sha(path):return hashlib.sha256(Path(path).read_bytes()).hexdigest()

def identity():
    value=dict(cohort='DIRECT_NVML_V1',provider='ctypes_nvml_isolated',
        helper_sha256=sha(h.SCRIPTS/'nvml_memory_probe.py'),timeout_seconds=3.0,
        gpu_floor_bytes=1024*h.MIB,ram_floor_bytes=1536*h.MIB,
        sampler_sha256=sha(h.SCRIPTS/'sampler.py'),
        original_launcher_sha256=sha(h.SCRIPTS/'launcher.py'),
        integration_sha256=sha(Path(__file__)),
        observation_sampler='Unchanged nvidia-smi/status sampler, descriptive only; control admission uses isolated direct NVML.',
        interpretation='New monitoring cohort; old timing never pooled. Unknown/failure/timeout abort; no cached observation authorizes work.')
    return value

@contextmanager
def installed(identity_log_dir):
    folder=Path(identity_log_dir);folder.mkdir(parents=True,exist_ok=True)
    original_resources=h.resources;original_save=h.save_json;ident=identity()
    original_save(folder/'monitor-identity.json',ident)
    with (folder/'monitor-queries.jsonl').open('x',buffering=1) as log:
        def resources():
            begin=time.monotonic_ns()
            try:
                result=probe.resources(env=h.ENV)
                log.write(json.dumps(dict(success=True,begin_ns=begin,end_ns=time.monotonic_ns(),observation=result))+'\n')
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
        h.resources=resources;h.save_json=save
        try:yield ident
        finally:h.resources=original_resources;h.save_json=original_save

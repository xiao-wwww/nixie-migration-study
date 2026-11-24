"""Full tracked-allocation roundtrip: covers all live tensor data and cache."""
from diagnostic_migration import case
from launcher import start_daemon

start_daemon(shmem='512m',diagnostic=True,event_trace=True)
case('diagnostic-full-residency-few-large',repeat=3,full_residency=True)
case('diagnostic-full-residency-many-small',pattern='many-small',repeat=3,full_residency=True)
print('FULL_RESIDENCY_DIAGNOSTIC_COMPLETE',flush=True)

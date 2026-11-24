"""Shared driver gate around the frozen independent backend-order validator."""
import hashlib
from pathlib import Path
from validate_backend_order import audit,rows,SHM_EVENTS,MIGRATION_EVENTS,AUXILIARY_EVENTS

def run(folder):
    folder=Path(folder);trace=folder/'daemon.trace.log'
    if not trace.exists():trace=folder/'daemon.stdout.log'
    if not trace.exists():
        return dict(gate_pass=False,status='UNMEASURED_MISSING_TRACE',report=None,input_file=None,
                    reason='Absence of a trace cannot establish absence of migrations.')
    events,malformed=rows(trace);report=audit(events)
    migration_records=[e for e in events if e.get('event_type') in MIGRATION_EVENTS|SHM_EVENTS|(AUXILIARY_EVENTS-{'migration_workers_drained'})]
    if malformed:
        status='UNMEASURED_MALFORMED_TRACE';passed=False
    elif not migration_records and report['migration_operations']==0 and report['reservation_lifetimes']==0:
        status='NOT_APPLICABLE_NO_MIGRATION';passed=True
    else:
        status=report['status'];passed=status=='PASS_ORDERED_EVIDENCE'
    return dict(gate_pass=passed,status=status,report=report,input_file=str(trace),
        input_sha256=hashlib.sha256(trace.read_bytes()).hexdigest(),malformed_json_lines=malformed,
        migration_and_readiness_event_count=len(migration_records),
        validator_sha256=hashlib.sha256(Path(__file__).with_name('validate_backend_order.py').read_bytes()).hexdigest(),
        scope='No raw checker result is rewritten. No-migration exemption requires an existing parseable authoritative trace with zero migration/readiness events. Cancellation-only is not coverage.')

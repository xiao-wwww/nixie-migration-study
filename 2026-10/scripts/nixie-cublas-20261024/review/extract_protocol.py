"""One-time extraction against the NEW cohort copy only; no old-file writes."""
from pathlib import Path

p = Path(__file__).resolve().parents[1] / "scripts/validate_hybrid.py"
text = p.read_text()
assert "def validate_protocol(" not in text
head, tail = text.split("    begins={};ends={}\n", 1)
body, tail = tail.split("    processes_after=folder/'processes-after.log'\n", 1)
body = "    begins={};ends={}\n" + body
body = body.replace("    start=result.get('go_monotonic_ns',0)\n    end=max(completed.values(),default=start)\n",
                    "    start=measurement_start_ns\n    end=measurement_end_ns\n")
before_report, after_report = tail.split("    report=dict(status=", 1)
report_body, after_write = after_report.split("    (folder/'hybrid-validation.json').write_text", 1)
report = "    report=dict(status=" + report_body
report = report.replace("        fixed_work_iterations_each=expected_iterations,full_integrity_tasks=len(completed),\n", "")
generic = '''def validate_protocol(*, daemon_events, sidecar_records, completed_by_pid,
                      backend, budget_bytes, max_active,
                      measurement_start_ns, measurement_end_ns,
                      require_migration=False, require_two_active=False):
    """Pure protocol checks; caller independently validates application results.

    completed_by_pid maps only successfully completed PIDs to monotonic_ns.
    No synthetic workload metadata, tensor checksum, or iteration count is used.
    Input dictionaries and logs are not changed.
    """
    errors=[]
    events=daemon_events
    completed=completed_by_pid
    budget=budget_bytes
    maximum=max_active
    if not (type(measurement_start_ns) is int and type(measurement_end_ns) is int
            and 0 <= measurement_start_ns <= measurement_end_ns):
        raise ValueError('Invalid monotonic measurement window')
    if any(type(pid) is not int or pid <= 0 or type(stamp) is not int or stamp <= 0
           for pid,stamp in completed.items()):
        raise ValueError('Completed PID/time map must contain positive integers')
'''
generic += body + report + "    return report\n\n\n"
call = '''    protocol=validate_protocol(daemon_events=events,sidecar_records=sidecar_records,
        completed_by_pid=completed,backend=backend,budget_bytes=budget,max_active=maximum,
        measurement_start_ns=result.get('go_monotonic_ns',0),
        measurement_end_ns=max(completed.values(),default=result.get('go_monotonic_ns',0)),
        require_migration=require_migration,require_two_active=require_two_active)
    errors.extend(protocol['errors'])
    processes_after=folder/'processes-after.log'
'''
new_report = '''    report=dict(protocol,status='PASS' if not errors else 'FAIL',errors=sorted(set(errors)),
        fixed_work_iterations_each=expected_iterations,full_integrity_tasks=len(completed))
    (folder/'hybrid-validation.json').write_text'''
new = head + call + before_report + new_report + after_write
new = new.replace("def validate(folder,require_migration=False,require_two_active=False):", generic + "def validate(folder,require_migration=False,require_two_active=False):", 1)
compile(new, str(p), 'exec')
p.write_text(new)
print('Extracted pure validate_protocol in new cohort copy only')

"""Read old, sealed task logs without changing them; summarize terminal attempts."""
import hashlib
import json
from pathlib import Path


def records(path):
    result = []
    for number, line in enumerate(path.read_text(errors='replace').splitlines(), 1):
        payload = line.split('NIXIE_EVENT ', 1)[-1] if 'NIXIE_EVENT ' in line else line
        if not payload.startswith('{'):
            continue
        try:
            item = json.loads(payload)
        except ValueError:
            continue
        item['_line'] = number
        result.append(item)
    return result


def audit(root):
    rows = []
    for name, task in [
        ('20261024-021912-076708-nixie-seed21-pressure100', 'train'),
        ('20261024-022033-378748-nixie-seed20-pressure100', 'llm'),
    ]:
        folder = root / 'real-app-runs' / name
        raw = folder / (task + '.log')
        ev = records(raw)
        daemon = records(folder / 'daemon.trace.log')
        for end in (e for e in ev if e.get('event_type') == 'quiesce_end' and e.get('sync_success') is False):
            pid, seq = end['pid'], end['sequence']
            begin = next(e for e in ev if e.get('event_type') == 'quiesce_begin' and e.get('sequence') == seq)
            complete = [e for e in ev if e.get('event_type', e.get('event')) == 'complete']
            before = [e for e in daemon if e.get('event_type') == 'hybrid_stop_start'
                      and pid in e.get('target_pids', []) and e['monotonic_ns'] <= begin['monotonic_ns']]
            after = [e for e in daemon if e.get('event_type') == 'hybrid_active_set'
                     and pid in e.get('os_confirmed_dead_pids', []) and e['monotonic_ns'] >= end['monotonic_ns']]
            row = dict(run=name, task=task, pid=pid, begin=begin, end=end,
                       preceding_stop=before[-1] if before else None,
                       following_os_dead=after[0] if after else None,
                       complete=complete[-1] if complete else None,
                       source_sha256=hashlib.sha256(raw.read_bytes()).hexdigest(),
                       diagnosis='Old trace does not contain a CUDA stage or error code; exact historical error cannot be recovered.')
            rows.append(row)
    return rows


if __name__ == '__main__':
    import argparse
    p = argparse.ArgumentParser()
    p.add_argument('old_root', type=Path)
    p.add_argument('output', type=Path)
    a = p.parse_args()
    if a.output.exists():
        raise FileExistsError(a.output)
    result = audit(a.old_root)
    a.output.write_text(json.dumps(result, indent=2) + '\n')
    print(json.dumps(result, indent=2))

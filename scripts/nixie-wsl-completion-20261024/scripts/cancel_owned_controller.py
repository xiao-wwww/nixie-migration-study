"""Interrupt one exactly named current-user experiment controller for its own cleanup."""
import os,signal,sys,json,time
from pathlib import Path
import launcher as h
target=sys.argv[1]
assert target in {'run_capacity_hostfix_gates.py','run_capacity_nixie_matrix.py','run_mixed_suite.py'}
found=[]
for entry in Path('/proc').iterdir():
    if not entry.name.isdigit() or int(entry.name)==os.getpid():continue
    try:
        if entry.stat().st_uid!=os.getuid() or not (entry/'exe').resolve().name.startswith('python'):continue
        argv=[os.fsdecode(x) for x in (entry/'cmdline').read_bytes().split(b'\0') if x]
        scripts=[x for x in argv[1:] if not x.startswith('-')]
        if scripts and Path(scripts[0]).name==target:found.append(dict(pid=int(entry.name),argv=argv,stat=(entry/'stat').read_text()))
    except (OSError,ValueError):pass
assert len(found)==1,found
d=h.ROOT/'controller-interrupts';d.mkdir(exist_ok=True)
h.save_json(d/(h.stamp()+'.json'),dict(monotonic_ns=time.monotonic_ns(),reason=sys.argv[2],controller=found[0],signal='SIGINT',cleanup='Controller catches KeyboardInterrupt then cleans only owned children and restores daemon'))
os.kill(found[0]['pid'],signal.SIGINT)
print(json.dumps(found))

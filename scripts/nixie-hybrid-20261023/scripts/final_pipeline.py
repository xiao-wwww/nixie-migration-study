"""Sequential final-binary cohort; stop on the first failed phase."""
import subprocess
import sys
import launcher as h
folder=h.ROOT/'controllers'/h.stamp();folder.mkdir(parents=True)
phases=[('negative',[sys.executable,str(h.SCRIPTS/'run_negative_gates.py')])]
phases += [(phase,[sys.executable,str(h.SCRIPTS/'run_hybrid.py'),phase]) for phase in ('regression','spatial-smoke','hybrid-smoke','pilot','matrix','profile','restore')]
for phase,argv in phases:
    started=h.time.monotonic_ns()
    print('PHASE_START '+phase,flush=True)
    with (folder/(phase+'.log')).open('w') as log:
        p=subprocess.Popen(argv,cwd=h.REPO,stdout=subprocess.PIPE,stderr=subprocess.STDOUT,text=True)
        for line in p.stdout:log.write(line);log.flush();print(line,end='',flush=True)
        code=p.wait()
    with (folder/'phases.jsonl').open('a') as out:out.write(h.json.dumps(dict(phase=phase,argv=argv,exit_code=code,monotonic_ns=started,duration_ns=h.time.monotonic_ns()-started))+'\n')
    h.mirror(folder)
    if code:print('PIPELINE_FAILED '+phase,flush=True);raise SystemExit(code)
print('FINAL_PIPELINE_PASS '+str(folder),flush=True)

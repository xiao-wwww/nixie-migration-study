"""Bounded WSS sweep with unchanged baseline daemon; stops on first failure."""
from launcher import ROOT, run_case, save_json

results=[]
for wss in (128,256,512,768):
    for backend,tasks,label in [('native',(1,),'native-single'),
                                ('nixie',(1,),'nixie-single'),
                                ('nixie',(1,2),'nixie-dual')]:
        path,result=run_case(f'P-{wss}-{label}',backend,tasks,mode='allocation',wss=wss,
                             seconds=3,hold=1,interval=1)
        results.append(dict(wss_mib_each=wss,backend=backend,tasks=list(tasks),
                            path=str(path),status=result['status']))
        save_json(ROOT/'pilot-matrix-results.json',results)
        if result['status']!='PASS':
            raise SystemExit('Pilot stopped on failure; raw evidence retained: '+str(path))

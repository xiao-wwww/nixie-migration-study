import json,sys
import launcher as h
import run_hybrid as hybrid
from run_cublas import capture_daemon,finish_daemon

if __name__=='__main__':
    rows=[]
    try:
        d=h.ROOT/'cupti-runs'/(h.stamp()+'-native12-9-control');d.mkdir(parents=True)
        rc,_=h.command(d,'collector',[h.PYTHON,'-u',h.SCRIPTS/'cupti_activity_probe.py','--cupti-root',h.ROOT/'tools/cupti/cuda-cupti-12-9',
            '--run-dir',d/'payload','--backend','native','--mode','dual-stream','--rounds','4'],timeout=40,required=False)
        h.mirror(d)
        cases=[('native','single-stream-pair',None),('native','dual-stream',None),('native','two-process',None),('nixie','two-process',1),('nixie','two-process',2)]
        for backend,mode,limit in cases:
            if backend=='nixie':hybrid.start(512,limit==2)
            for repeat in range(3):
                d=h.ROOT/'cupti-runs'/(h.stamp()+f'-{backend}-{mode}-limit{limit}-r{repeat}');d.mkdir(parents=True)
                c,offsets=capture_daemon()
                rc,_=h.command(d,'runner',[sys.executable,'-u',h.SCRIPTS/'run_cupti_overlap.py','--run-dir',d/'payload',
                    '--backend',backend,'--mode',mode,'--rounds','8'],timeout=90,required=False)
                finish_daemon(d,offsets);h.save_json(d/'daemon-config.json',c)
                row=dict(path=str(d),backend=backend,mode=mode,max_active=limit,repeat=repeat,exit_code=rc)
                h.save_json(d/'outcome.json',row);h.mirror(d);rows.append(row);h.save_json(h.ROOT/'cupti-suite-summary.json',rows)
                print('CUPTI_CASE '+json.dumps(row),flush=True)
                if rc:break
    finally:hybrid.start(None,False,False)

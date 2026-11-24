import argparse,json,sys
from pathlib import Path
import launcher as h
import run_hybrid as hybrid
from run_cublas import capture_daemon,finish_daemon

if __name__=='__main__':
    ap=argparse.ArgumentParser();ap.add_argument('phase',choices=['native','nixie']);a=ap.parse_args()
    rows=[]
    try:
        if a.phase=='native':
            d=h.ROOT/'overlap-runs'/(h.stamp()+'-cupti-native');d.mkdir(parents=True)
            rc,_=h.command(d,'probe',[h.PYTHON,'-u',h.SCRIPTS/'overlap_diagnostics.py','--run-dir',d/'payload','--probe'],timeout=60,required=False)
            h.mirror(d);print('CUPTI_EXIT='+str(rc),flush=True)
            configs=[(None,False,'native',mode) for mode in ['single-stream-pair','dual-stream','two-process']]
        else:configs=[(512,False,'nixie','two-process'),(512,True,'nixie','two-process')]
        for cap,multi,backend,mode in configs:
            if backend=='nixie':hybrid.start(cap,multi)
            for repeat in range(3):
                d=h.ROOT/'overlap-runs'/(h.stamp()+f'-{backend}-{mode}-limit{2 if multi else 1}-r{repeat}');d.mkdir(parents=True)
                config,offsets=capture_daemon()
                rc,_=h.command(d,'runner',[sys.executable,'-u',h.SCRIPTS/'run_overlap.py','--run-dir',d/'payload',
                    '--backend',backend,'--mode',mode],timeout=90,required=False)
                finish_daemon(d,offsets);h.save_json(d/'daemon-config.json',config)
                row=dict(path=str(d),backend=backend,mode=mode,limit=2 if multi else 1,repeat=repeat,exit_code=rc)
                h.save_json(d/'outcome.json',row);h.mirror(d);rows.append(row)
                print('OVERLAP_RUN '+json.dumps(row),flush=True)
                if rc:break
        h.save_json(h.ROOT/('overlap-'+a.phase+'-summary.json'),rows)
    finally:
        if a.phase=='nixie':hybrid.start(None,False,False)

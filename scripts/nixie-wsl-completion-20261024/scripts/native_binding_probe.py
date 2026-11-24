import os,shutil,subprocess
import launcher as h
d=h.ROOT/'diagnostics'/('native-bindings-'+h.stamp());d.mkdir(parents=True)
env=h.ENV.copy();env['LD_DEBUG']='bindings';env['LD_DEBUG_OUTPUT']=str(d/'ld-bindings')
env['CUBLAS_WORKSPACE_CONFIG']=':4096:8'
code,out=h.command(d,'probe',[h.PYTHON,'-u',str(h.SCRIPTS/'gemm_probe.py')],env=env,timeout=60,required=False)
lines=[]
for p in d.glob('ld-bindings*'):
    lines.extend(x for x in p.read_text(errors='replace').splitlines() if 'cublas' in x.lower() and 'binding file' in x)
(d/'cublas-bindings.txt').write_text('\n'.join(lines)+'\n')
h.mirror(d);print('NATIVE_BINDINGS '+str(d)+' exit='+str(code),flush=True)
raise SystemExit(code)

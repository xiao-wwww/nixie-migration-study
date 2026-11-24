import launcher as h
folder=h.ROOT/'diagnostics'/h.stamp();folder.mkdir(parents=True)
for name,extra in [('existing-env',''),('explicit-existing-cupti-library','/home/biubiu/nixie-test-venv/lib/python3.10/site-packages/nvidia/cuda_cupti/lib')]:
    env=h.ENV.copy()
    if extra:env['LD_LIBRARY_PATH']+=':'+extra
    rc,out=h.command(folder,name,[h.PYTHON,'-u',str(h.SCRIPTS/'probe_cupti.py')],env=env,timeout=20,required=False)
    print(name,rc,out,flush=True)
h.mirror(folder)

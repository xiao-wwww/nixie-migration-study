import hashlib,json,shutil,subprocess
from pathlib import Path
import launcher as h

def snapshot(folder):
    folder.mkdir(parents=True,exist_ok=True)
    tracked=subprocess.check_output(['git','diff','--name-only','HEAD'],cwd=h.REPO,text=True).splitlines()
    new=subprocess.check_output(['git','ls-files','--others','--exclude-standard'],cwd=h.REPO,text=True).splitlines()
    hashes={}
    for name in tracked+new:
        p=h.REPO/name
        if p.is_file() and p.suffix in ('.rs','.toml','.lock'):
            target=folder/'files'/name;target.parent.mkdir(parents=True,exist_ok=True)
            shutil.copy2(p,target);hashes[name]=hashlib.sha256(p.read_bytes()).hexdigest()
    h.command(folder,'git-head',['git','rev-parse','HEAD'])
    h.command(folder,'git-status',['git','status','--short'])
    h.command(folder,'git-diff',['git','diff','--no-ext-diff','HEAD'])
    binaries={}
    for name in ['nixie','libnixiesidecar.so']:
        p=h.REPO/'target/release'/name
        dest=folder/'binaries'/name;dest.parent.mkdir(exist_ok=True)
        shutil.copy2(p,dest);binaries[name]=hashlib.sha256(p.read_bytes()).hexdigest()
    h.save_json(folder/'source-manifest.json',dict(source_sha256=hashes,binary_sha256=binaries))
    if (h.ROOT/'build-manifest.json').exists():shutil.copy2(h.ROOT/'build-manifest.json',folder/'build-manifest.json')
    h.mirror(folder)

if __name__=='__main__':
    import sys
    snapshot(h.ROOT/sys.argv[1])

"""Final CPU evidence suite after all experiment/analysis scripts are frozen."""
import hashlib,json,re,sys
import launcher as h

def hashes():
    return {p.name:hashlib.sha256(p.read_bytes()).hexdigest() for p in sorted(h.SCRIPTS.glob('*.py'))}

if __name__=='__main__':
    folder=h.ROOT/'final-cpu-validation'/h.stamp();folder.mkdir(parents=True)
    before=hashes();h.save_json(folder/'scripts-before.json',before)
    code,out=h.command(folder,'all-evidence-tests',[sys.executable,'-m','unittest','discover','-s',str(h.SCRIPTS),'-p','test_*.py','-v'],timeout=300,required=False)
    after=hashes();h.save_json(folder/'scripts-after.json',after)
    counts=re.findall(r'Ran (\d+) tests? in ([\d.]+)s',out)
    result=dict(status='PASS' if code==0 and before==after else 'FAIL',exit_code=code,
        tests=int(counts[-1][0]) if counts else None,test_elapsed_s=float(counts[-1][1]) if counts else None,
        scripts_unchanged=before==after,script_count=len(before),folder=str(folder),
        scope='CPU fixtures, protocol/checker, monitor, aggregation and plotting-input tests. No additional GPU correctness or branch coverage claim.')
    h.save_json(folder/'summary.json',result);h.mirror(folder)
    h.save_json(h.ROOT/'final-cpu-validation.json',result);h.save_json(h.MIRROR/'final-cpu-validation.json',result)
    print(json.dumps(result),flush=True)
    raise SystemExit(0 if result['status']=='PASS' else 1)

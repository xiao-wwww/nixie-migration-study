"""Independent CPU-only AST/read-path review; no controller main is executed."""
import argparse,ast,hashlib,json
from pathlib import Path

HERE=Path(__file__).resolve().parent
def sha(path):return hashlib.sha256(path.read_bytes()).hexdigest()
def parse(name):return ast.parse((HERE/name).read_text())
def function(tree,name):return next(n for n in tree.body if isinstance(n,ast.FunctionDef) and n.name==name)
def dump(node):return ast.dump(node,include_attributes=False)
def nested(tree,name):
    main=function(tree,'main');return next(n for n in ast.walk(main) if isinstance(n,ast.FunctionDef) and n.name==name)
def live_attempt(tree):
    main=function(tree,'main')
    candidates=[n for n in ast.walk(main) if isinstance(n,ast.Try) and n.finalbody and any(isinstance(x,ast.Call)
        and isinstance(x.func,ast.Attribute) and x.func.attr=='set' and isinstance(x.func.value,ast.Name)
        and x.func.value.id=='stop_publisher' for x in ast.walk(n))]
    return max(candidates,key=lambda n:len(dump(n)))
def sha_namespace(tree):
    allowed={'hashlib','ctypes','mmap','stat','time','os','pathlib'};body=[]
    for node in tree.body:
        if isinstance(node,ast.Import):
            aliases=[alias for alias in node.names if alias.name in allowed]
            if aliases:body.append(ast.Import(names=aliases))
        elif isinstance(node,ast.ImportFrom) and node.module in allowed:body.append(node)
        elif isinstance(node,ast.Assign) and any(isinstance(t,ast.Name) and t.id in {'DIRECT_HASH_PATHS','DIRECT_HASH_RECEIPTS'} for t in node.targets):body.append(node)
        elif isinstance(node,ast.FunctionDef) and node.name in {'file_identity','direct_sha256','sha'}:body.append(node)
    namespace={};exec(compile(ast.fix_missing_locations(ast.Module(body=body,type_ignores=[])),'<actual-sha-subset>','exec'),namespace)
    return namespace
def main():
    p=argparse.ArgumentParser();p.add_argument('--output',type=Path,required=True);a=p.parse_args()
    if a.output.exists():raise ValueError('New report required')
    names=['e5_cohort_case_v4b.py','freeze_cohort_inputs_v4.py'];original=parse('e5_cohort_case_v4.py');controller=parse(names[0]);probe=parse('direct_sha256_probe.py')
    result=dict(schema='e5-direct-hash-integration-readiness-v1',status='FAIL',source_sha256={n:sha(HERE/n) for n in names},checks=[],files=[],scope='Actual selected hashing functions only; never imports project helpers or executes controller/freezer main, CUDA or daemon')
    try:
        assert dump(live_attempt(original))==dump(live_attempt(controller));result['checks'].append('main_experimental_try_finally_AST_unchanged')
        for name in ['sample','wait_for','background','operation','release','finish_ready','safe_start','live_children']:
            assert dump(nested(original,name))==dump(nested(controller,name)),name
        result['checks'].append('sample_guards_ownership_release_cleanup_helpers_AST_unchanged')
        frozen=json.loads((HERE/'e5-cohort-cpu-preload-04/input-freeze.json').read_text());expected=frozen['forward_library_sha256']
        for name in names:
            tree=parse(name)
            for helper in ['file_identity','direct_sha256']:assert dump(function(tree,helper))==dump(function(probe,helper)),name+'/'+helper
            ns=sha_namespace(tree)
            assert 'os' in ns and set(ns['DIRECT_HASH_PATHS'])==set(expected)
            # Prove the ordinary hash branch remains the predecessor's exact AST.
            baseline=parse('e5_cohort_case_v4.py' if name==names[0] else 'freeze_cohort_inputs_v3.py')
            old=function(baseline,'sha');new=function(tree,'sha')
            assert [dump(n) for n in old.body]==[dump(n) for n in new.body[2:]],name+'/ordinary_sha_branch'
            for path,wanted in expected.items():
                observed=ns['sha'](path);receipt=ns['DIRECT_HASH_RECEIPTS'][-1]
                assert observed==wanted and receipt['sha256']==wanted and receipt['path']==path and receipt['cached_read_fallback'] is False
                result['files'].append(dict(implementation=name,expected_sha256=wanted,observed_sha256=observed,receipt=receipt))
            # A small existing non-whitelisted JSON exercises the unchanged fallback.
            small=HERE/'native-A-worker-equivalence-gate-v1.json';before=len(ns['DIRECT_HASH_RECEIPTS'])
            assert ns['sha'](small)==sha(small) and len(ns['DIRECT_HASH_RECEIPTS'])==before
        result['checks'].extend(['embedded_direct_functions_AST_identical_to_successful_probe','exact_two_library_whitelist',
                                'both_actual_sha_dispatchers_match_frozen_DSO_hashes','ordinary_small_file_hash_unchanged'])
        assert result['source_sha256']=={n:sha(HERE/n) for n in names},'Source changed during review'
        result['status']='PASS'
    except BaseException as exc:result['error']=repr(exc)
    with a.output.open('x') as stream:json.dump(result,stream,indent=2);stream.write('\n')
    print(json.dumps(dict(status=result['status'],source_sha256=result['source_sha256'],checks=result['checks'],error=result.get('error'))),flush=True)
    raise SystemExit(0 if result['status']=='PASS' else 1)
if __name__=='__main__':main()

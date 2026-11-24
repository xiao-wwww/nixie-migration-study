"""Create fresh successors with exact, already-probed direct-I/O hashing.

Only the two canonical frozen cuBLAS libraries use direct I/O. No cache eviction,
resource threshold change, CUDA initialization or workload modification occurs.
"""
import ast
import hashlib
import json
from pathlib import Path

HERE = Path(__file__).resolve().parent
probe = (HERE/'direct_sha256_probe.py').read_text(encoding='utf-8-sig')
tree = ast.parse(probe)
functions = '\n\n'.join(ast.get_source_segment(probe, node) for node in tree.body
                         if isinstance(node, ast.FunctionDef) and node.name in ('file_identity','direct_sha256'))
assert functions.count('def file_identity(')==1 and functions.count('def direct_sha256(')==1
constants = """DIRECT_HASH_PATHS=frozenset((
    '/home/biubiu/nixie-test-venv/lib/python3.10/site-packages/nvidia/cublas/lib/libcublas.so.12',
    '/home/biubiu/nixie-test-venv/lib/python3.10/site-packages/nvidia/cublas/lib/libcublasLt.so.12'))
DIRECT_HASH_RECEIPTS=[]

"""
branch = """def sha(path):
    canonical=str(Path(path).resolve(strict=True))
    if canonical in DIRECT_HASH_PATHS:
        digest,receipt=direct_sha256(canonical)
        DIRECT_HASH_RECEIPTS.append(dict(receipt,sha256=digest))
        return digest
"""

def create(source_name,target_name,controller):
    text=(HERE/source_name).read_text(encoding='utf-8-sig')
    assert text.count('def sha(path):\n')==1
    text=text.replace('import hashlib\n','import hashlib\nimport ctypes\nimport mmap\nimport stat\n',1)
    if 'import time\n' not in text:text=text.replace('import stat\n','import stat\nimport time\n',1)
    text=text.replace('def sha(path):\n',constants+functions+'\n\n'+branch,1)
    if controller:
        text=text.replace('E5 v4: W2048 candidate support and per-process Linux memory diagnostics.',
                          'E5 v4b: bounded direct-I/O verification of the two frozen cuBLAS DSOs.',1)
        before="    def assert_inputs():\n"
        after="    if set(forward_libraries)!=set(DIRECT_HASH_PATHS):raise RuntimeError('Exact direct-I/O library whitelist differs from external freeze')\n"+before
        assert text.count(before)==1;text=text.replace(before,after,1)
        before="helper_sha256={k:sha(v) for k,v in helpers.items()},forward_library_sha256=forward_libraries,"
        after=before+"\n        forward_hash_io_receipts=list(DIRECT_HASH_RECEIPTS),"
        assert text.count(before)==1;text=text.replace(before,after,1)
    else:
        before="    names={Path(path).name for path in libraries}\n"
        after="    if set(libraries)!=set(DIRECT_HASH_PATHS):raise RuntimeError('Exact direct-I/O library whitelist differs')\n"+before
        assert text.count(before)==1;text=text.replace(before,after,1)
        before="    result['forward_library_sha256']=libraries\n"
        after=before+"    result['forward_hash_io_receipts']=list(DIRECT_HASH_RECEIPTS)\n"
        assert text.count(before)==1;text=text.replace(before,after,1)
    ast.parse(text)
    target=HERE/target_name
    with target.open('x',encoding='utf-8',newline='\n') as stream:stream.write(text)
    return dict(file=target_name,sha256=hashlib.sha256(target.read_bytes()).hexdigest(),source=source_name)

records=[create('e5_cohort_case_v4.py','e5_cohort_case_v4b.py',True),
         create('freeze_cohort_inputs_v3.py','freeze_cohort_inputs_v4.py',False)]
print(json.dumps(records))

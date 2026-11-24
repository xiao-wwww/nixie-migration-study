"""CPU-only preparation receipt; never starts the cache-aware workload."""
import difflib, hashlib, json, py_compile, shutil, subprocess, sys
from pathlib import Path
import launcher as h
from run_cache_capacity import measured_calibration
from test_cache_capacity import equivalent_math


def main():
    scripts = Path(__file__).parent
    original = (scripts/'capacity_worker.py').read_text()
    cache = (scripts/'capacity_cache_worker.py').read_text()
    assert equivalent_math(original,cache), 'training AST changed outside reviewed instrumentation'
    names = ['capacity_cache_worker.py','run_cache_capacity.py','validate_cache_capacity.py','test_cache_capacity.py']
    for name in names:
        py_compile.compile(str(scripts/name),doraise=True)
    test = subprocess.run([sys.executable,'-m','unittest','test_cache_capacity','-v'],cwd=scripts,capture_output=True,text=True)
    solos = [h.ROOT/'capacity-runs'/name for name in ['20261024-030302-667235-solo-w10240-s20-n1','20261024-030313-102404-solo-w10240-s21-n1']]
    calibration = measured_calibration(solos)
    receipt = dict(status='CPU_READY_NOT_GPU_RUN',tests_exit_code=test.returncode,tests=6,training_ast_equivalent=True,
                   original_worker_sha256=hashlib.sha256((scripts/'capacity_worker.py').read_bytes()).hexdigest(),
                   cache_worker_sha256=hashlib.sha256((scripts/'capacity_cache_worker.py').read_bytes()).hexdigest(),
                   runner_sha256=hashlib.sha256((scripts/'run_cache_capacity.py').read_bytes()).hexdigest(),
                   validator_sha256=hashlib.sha256((scripts/'validate_cache_capacity.py').read_bytes()).hexdigest(),
                   allowed_diff=['subprocess import','fixed Native/W10240/32-step scope guard','optional cache argument',
                                 'cache instrumentation function','distinct cohort label','optional first-step cache hook'],
                   calibration=calibration,
                   sequence='A first optimizer step -> exact state/gradient/storage-preserving cache trim -> A holds -> B measured admission and completion -> observed B OS exit -> A measured resume')
    assert test.returncode == 0, test.stdout+test.stderr
    review = scripts.parent/'review'
    files = {'cache-capacity-freeze.json':json.dumps(receipt,indent=2)+'\n',
             'cache-capacity-cpu-tests.log':test.stdout+test.stderr,
             'cache-worker-math-equivalence.diff':''.join(difflib.unified_diff(original.splitlines(True),cache.splitlines(True),fromfile='capacity_worker.py (unchanged)',tofile='capacity_cache_worker.py (separate cohort)'))}
    for name,text in files.items():
        (review/name).write_text(text)
        (h.ROOT/'review'/name).write_text(text)
    print(json.dumps(receipt,indent=2))


if __name__ == '__main__':
    main()

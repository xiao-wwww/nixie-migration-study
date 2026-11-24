"""Create a separate fixed-work harness without changing the earlier evidence."""
from pathlib import Path
import shutil

dest=Path(__file__).resolve().parent
source=dest.parents[1]/'nixie-research-20261023/scripts'
for name in ('launcher.py','workload.py','sampler.py','parser.py','analyze.py','test_parser.py'):
    shutil.copy2(source/name,dest/name)

def replace(name,old,new):
    p=dest/name;text=p.read_text()
    if text.count(old)!=1:raise RuntimeError(f'{name}: context count {text.count(old)}')
    p.write_text(text.replace(old,new))

replace('launcher.py',"ROOT = Path(os.environ.get('NIXIE_EXPERIMENT_ROOT', '/home/biubiu/nixie-experiments/research-20261023'))",
        "ROOT = Path(os.environ.get('NIXIE_EXPERIMENT_ROOT', '/home/biubiu/nixie-experiments/auto-residency-20261023'))")
replace('launcher.py','actions=None, hold_until_release=False, poll_ms=20, block_mib=16):',
        'actions=None, hold_until_release=False, poll_ms=20, block_mib=16, task_arguments=None, before_go=None):')
replace('launcher.py',"            if backend=='nixie':\n                argv=[NIXIE,'run']+argv",
        "            argv+=list((task_arguments or {}).get(task,[]))\n            if backend=='nixie':\n                argv=[NIXIE,'run']+argv")
replace('launcher.py',"        (folder/'go').write_text(str(time.monotonic_ns()))",
        "        if before_go:\n            before_go(folder,processes,result)\n        (folder/'go').write_text(str(time.monotonic_ns()))")
replace('launcher.py',"pattern=pattern,poll_ms=poll_ms,block_mib=block_mib,",
        "pattern=pattern,poll_ms=poll_ms,block_mib=block_mib,task_arguments=task_arguments,\n        workload_sha256=hashlib.sha256((SCRIPTS/'workload.py').read_bytes()).hexdigest(),")
replace('workload.py','    parser.add_argument("--seconds", type=float, default=30.0)',
        '    parser.add_argument("--seconds", type=float, default=30.0)\n    parser.add_argument("--iterations", type=int, default=None)')
replace('workload.py','    if result.hold_until_release and not result.run_dir:',
        '    if result.iterations is not None and result.iterations < 1:\n        parser.error("iterations must be positive")\n    if result.hold_until_release and not result.run_dir:')
replace('workload.py','        while time.monotonic_ns() < deadline:',
        '        while time.monotonic_ns() < deadline and (self.args.iterations is None or self.iterations < self.args.iterations):')
replace('workload.py','            self.iterations += 1\n            now = time.monotonic_ns()',
        '''            self.iterations += 1
            now = time.monotonic_ns()
            if self.args.iterations is not None:
                self.emit("iteration_complete", iteration=self.iterations,
                          iteration_elapsed_ns=now-iteration_start,
                          note="Host-observed synchronized operation latency; includes Nixie waiting")''')
replace('workload.py','        self.verify("run_end")',
        '''        if self.args.iterations is not None and self.iterations != self.args.iterations:
            raise TimeoutError(f"Fixed-work target {self.args.iterations} not reached: {self.iterations}")
        self.verify("run_end")''')
replace('analyze.py','    daemon = metadata.get("daemon") or {}\n    if daemon.get("diagnostic_eviction")',
        '''    daemon = metadata.get("daemon") or {}
    if daemon.get("residency_budget_mib") or metadata.get("experiment_mode") == "AUTOMATIC_RESIDENCY_BUDGET_PROTOTYPE":
        return "automatic_residency_budget_prototype"
    if daemon.get("diagnostic_eviction")''')
for name in ('run_pilot.py','build.py'):
    p=dest/name
    p.write_text(p.read_text().replace("sys.path.insert(0,str(Path(__file__).resolve().parents[2]/'nixie-research-20261023/scripts'))",''))
print('SEPARATE_FIXED_WORK_HARNESS_READY')

"""Run frozen independent checks after one case, preserving every prior report."""
import argparse,hashlib,json,subprocess,sys
from pathlib import Path
HERE=Path(__file__).resolve().parent
def sha(p):return hashlib.sha256(Path(p).read_bytes()).hexdigest()
def load(p):return json.loads(Path(p).read_text(encoding='utf-8-sig'))
def main():
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('--launch',type=Path,required=True);p.add_argument('--launch-sha256',required=True);a=p.parse_args()
    if sha(a.launch)!=a.launch_sha256:raise RuntimeError('Launch identity changed')
    launch=load(a.launch);root=HERE/launch['case_name'];arrival=launch['arrival'];freeze=launch['bindings']['input_freeze']['sha256']
    if sha(root/'input-freeze.json')!=freeze:raise RuntimeError('Executed inputs differ from launch')
    checks=[('e5_cohort_audit_v10.py','cf40e49094f97ba9a19126dfe2a50de721f7e4db04f39dc2223799eae06dd676','independent-cohort-audit-v10.json'),
        ('e5_startup_audit_v7.py','f2e55f3d44044ba4bb974b36d7ab0a4d6a67d48c5d6e865d137cc5e02a6dcc2e','independent-startup-audit-v7.json')]
    reports=[]
    for name,digest,outname in checks:
        if sha(HERE/name)!=digest:raise RuntimeError('Checker identity changed')
        out=root/outname
        if out.exists():raise RuntimeError('Prior report preserved')
        args=[sys.executable,'-B',str(HERE/name),str(root),'--input-freeze-sha256',freeze,'--output',str(out)]
        if 'cohort_audit' in name:args+=['--positive-control',str(HERE/'nvml-process-namespace-positive-control-v1.json'),'--positive-control-sha256','40a05e8a270933e2fbcc08479eac030fde1ca632275567164056c67d58999d1d','--build-snapshot-root',str(HERE/'build-e5-01'),'--preload-root',str(HERE/f'e5-cohort-cpu-preload-v5-{arrival}-01')]
        child=subprocess.run(args,capture_output=True,text=True)
        if not out.exists():raise RuntimeError(child.stderr or child.stdout)
        report=load(out);reports.append(report)
        print(json.dumps(dict(file=outname,status=report['status'],errors=report.get('errors'),missing=report.get('missing'),scene_missing=report.get('scene_missing')),ensure_ascii=False))
    whole=reports[0]
    for key,name in [('protocol','independent-protocol-audit-v3.json'),('restore_schedule','independent-restore-schedule-audit-v2.json')]:
        if key in whole.get('gates',{}):
            with (root/name).open('x',encoding='utf-8') as f:json.dump(whole['gates'][key],f,indent=2);f.write('\n')
    print(json.dumps(dict(case=launch['case_name'],resources=whole.get('observations',{}).get('resources')),ensure_ascii=False))
    return 0 if all(r['status']=='PASS' for r in reports) else 1
if __name__=='__main__':raise SystemExit(main())

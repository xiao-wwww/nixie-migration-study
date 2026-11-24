"""Aggregate all twelve preplanned Native references without changing them."""
import hashlib
import json
from pathlib import Path
import statistics

HERE=Path(__file__).resolve().parent
def load(path):return json.loads(path.read_text(encoding='utf-8-sig'))
def sha(path):return hashlib.sha256(path.read_bytes()).hexdigest()

def main():
    output=HERE/'native-reference-summary-v1.json'
    if output.exists():raise RuntimeError('Existing summary is preserved')
    initial=load(HERE/'native-inputs-v1.json')
    remaining=load(HERE/'native-remaining-inputs-v1.json')
    planned=initial['initial_native_cases']+remaining['cases']
    if len(planned)!=12 or len({row['root'] for row in planned})!=12:raise RuntimeError('Fixed reference denominator differs')
    rows=[]
    for case in planned:
        root=HERE/case['root'];role=case['role']
        completion=load(root/'completion.json');audit=load(root/'independent-native-audit-v1.json')
        if completion['status']!='PASS_EXECUTION_PENDING_INDEPENDENT_AUDIT' or completion['exit_code']!=0 or completion['cleanup']['status']!='PASS':
            raise RuntimeError('Native execution failed: '+root.name)
        if audit['status']!='PASS' or not audit['reference_eligible'] or audit['errors'] or audit['missing'] or audit['checker_sha256']!=remaining['files']['e5_native_audit.py']:
            raise RuntimeError('Native reference audit failed: '+root.name)
        for relative in ('completion.json','design.json',role+'/result.json',role+'/numerical-profile.json'):
            if audit['inputs_sha256'].get(relative)!=sha(root/relative):raise RuntimeError('Audited summary input changed: '+root.name+'/'+relative)
        design=load(root/'design.json');result=load(root/role/'result.json')
        if design['script_sha256']['worker']!=initial['script_sha256']['worker'] or design['script_sha256']['controller']!=initial['script_sha256']['controller']:
            raise RuntimeError('Worker/controller scope differs')
        row=dict(root=root.name,role=role,repeat=case['repeat'],seed=result['seed'],arrival=case['arrival'],width=design['training']['width'],
                 independent_status=audit['status'],audit_sha256=sha(root/'independent-native-audit-v1.json'),
                 memory={key:result[key] for key in ('allocated_bytes','reserved_bytes','peak_allocated_bytes','peak_reserved_bytes')})
        if role=='A':
            requests=[json.loads(line) for line in (root/'A/requests.jsonl').read_text().splitlines()]
            row.update(requests=len(requests),tokens=sum(x['output_tokens'] for x in requests),
                       instrumented_e2e_ms=dict(minimum=min(x['e2e_ms'] for x in requests),median=statistics.median(x['e2e_ms'] for x in requests),maximum=max(x['e2e_ms'] for x in requests)))
        else:row.update(total_steps=result['steps'],pre_epoch_steps=result['pre_epoch_steps'],post_release_steps=result['post_release_steps'],test_accuracy=result['test_accuracy'])
        rows.append(row)
    report=dict(schema='e5-native-reference-summary-v1',status='PASS',planned=12,attempted=12,independently_eligible=12,
                formal_E5_cases=0,rows=rows,input_manifest_sha256={name:sha(HERE/name) for name in ('native-inputs-v1.json','native-remaining-inputs-v1.json','native-remaining-inputs-v2.json')},
                limits=['Native Torch allocator metrics are not new-core VMM residency or pressure evidence.',
                        'Full tensor/scalar digests are audited measurements; complete tensor payloads were not independently saved.',
                        'All latency includes full raw-logit validation; this is not E6 tail-latency performance.'],
                script_sha256=sha(Path(__file__)))
    with output.open('x',encoding='utf-8') as stream:json.dump(report,stream,indent=2,ensure_ascii=False,allow_nan=False);stream.write('\n')
    print(json.dumps(dict(status=report['status'],planned=12,independently_eligible=12,output=str(output))))

if __name__=='__main__':main()

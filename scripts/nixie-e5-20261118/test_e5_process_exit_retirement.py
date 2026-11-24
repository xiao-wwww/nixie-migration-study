"""Read-only actual-evidence mutations. No changes to any original case file."""
import copy
import json
from pathlib import Path
import unittest
import e5_protocol_audit_v3 as p

ROOT=Path(__file__).resolve().parent/'e5-cohort-cal-wait-steady-r1-05'
BASE_AUDIT=p.Audit

def report(mutator=None):
    class MutatedAudit(BASE_AUDIT):
        def read(self,root,relative):
            raw=super().read(root,relative)
            if mutator:raw=mutator(str(relative),raw)
            self.inputs[str(relative)]=p.sha(raw)
            return raw
    p.Audit=MutatedAudit
    try:return p.audit_case(ROOT)
    finally:p.Audit=BASE_AUDIT

def mutate_json(relative,change):
    def transform(name,raw):
        if name==relative:
            value=json.loads(raw);change(value);return json.dumps(value).encode()
        return raw
    return transform

def event_mutator(relative,phase,change):
    def transform(name,raw):
        if name!=relative:return raw
        lines=raw.decode().splitlines();changed=False
        for number,line in enumerate(lines):
            text=line.split('NIXIE_EVENT ',1)[-1]
            try:value=json.loads(text)
            except ValueError:continue
            if value.get('event_type')=='e5_cohort' and value.get('phase')==phase and not changed:
                change(value);lines[number]=json.dumps(value);changed=True
        if not changed:raise AssertionError('Fixture event absent')
        return ('\n'.join(lines)+'\n').encode()
    return transform

class ExitRetirementTests(unittest.TestCase):
    def test_actual_terminal_ledgers_remain_nonzero(self):
        value=report();self.assertEqual(value['status'],'PASS')
        for row in value['details']['credit_replay'].values():
            self.assertEqual(row['final_pending'],0);self.assertEqual(row['final_allocations'],2)
            self.assertEqual(row['terminal_committed_bytes'],34*p.MIB)
            self.assertFalse(row['terminal_ledger_zero'])
            self.assertEqual(row['ownership_retirement']['status'],'PROCESS_EXIT_OWNERSHIP_RETIRED')
    def reject(self,mutator,code=None):
        value=report(mutator);self.assertNotEqual(value['status'],'PASS')
        if code:self.assertIn(code,{row['code'] for row in value['errors']})
    def test_real_nonzero_exit_rejected(self):
        self.reject(mutate_json('exits/A.json',lambda x:x.update(exit_code=1)),'REAL_ROLE_EXIT_BINDING')
    def test_process_generation_change_rejected(self):
        self.reject(mutate_json('exits/B.json',lambda x:x['identity'].update(starttime_ticks=x['identity']['starttime_ticks']+1)),'REAL_ROLE_EXIT_BINDING')
    def test_missing_real_exit_is_incomplete(self):
        def change(name,raw):
            if name=='exits/C.json':raise FileNotFoundError('synthetic missing C exit')
            return raw
        self.reject(change)
    def test_registry_remaining_client_rejected(self):
        pid=json.loads((ROOT/'exits/A.json').read_text())['identity']['pid']
        def change(value):
            poll=value['polls'][-1];poll['inventory'].append({'pid':pid});poll['output']=json.dumps(poll['inventory'])
        self.reject(mutate_json('exits/A-registry-drain.json',change),'ROLE_REMAINS_IN_FINAL_DRAIN')
    def test_daemon_residual_buffers_not_waived(self):
        self.reject(event_mutator('daemon.trace.log','role_exit',lambda x:x['extra'].update(all_residual_buffers_absent=False)),'DAEMON_ROLE_EXIT_NOT_COMPLETE')
    def test_wrong_result_hash_rejected(self):
        self.reject(mutate_json('exits/C.json',lambda x:x.update(worker_result_sha256='0'*64)),'REAL_ROLE_EXIT_BINDING')
    def test_changed_nonexportable_source_scope_rejected(self):
        self.reject(mutate_json('source-manifest.json',lambda x:x.update(synthetic_tamper=True)),'PROCESS_EXIT_RETIREMENT_REQUIRES_EXACT_NONEXPORTABLE_CORE')
    def test_actual_pending_transaction_never_retired(self):
        def change(name,raw):
            if name!='A.log':return raw
            rows=[json.loads(line) for line in raw.decode().splitlines() if line.startswith('{')]
            credit=[row for row in rows if row.get('event_type')=='e5_credit' and 'credit' in row.get('extra',{})]
            last=copy.deepcopy(credit[-1]);last['phase']='reserve';last['monotonic_ns']+=1
            snapshot=last['extra']['credit'];snapshot['pending_bytes']=2*p.MIB
            last['extra']=dict(transaction_id=8,bytes=2*p.MIB,success=True,credit=snapshot)
            return raw+json.dumps(last).encode()+b'\n'
        self.reject(change,'ROLE_CREDIT_TRANSACTION_PENDING_AT_EXIT')
    def test_credit_event_after_observed_exit_rejected(self):
        exit_ns=json.loads((ROOT/'exits/A.json').read_text())['child_exit_observed_ns']
        def change(name,raw):
            if name!='A.log':return raw
            lines=raw.decode().splitlines()
            for number in range(len(lines)-1,-1,-1):
                try:value=json.loads(lines[number])
                except ValueError:continue
                if value.get('event_type')=='e5_credit':
                    value['monotonic_ns']=exit_ns+1;lines[number]=json.dumps(value);break
            return ('\n'.join(lines)+'\n').encode()
        self.reject(change,'ROLE_TERMINAL_CREDIT_LACKS_ACTUAL_EXIT_RETIREMENT')

if __name__=='__main__':
    tracked=['A.log','B.log','C.log','daemon.trace.log','source-manifest.json']+[f'exits/{role}.json' for role in 'ABC']
    before={name:p.sha((ROOT/name).read_bytes()) for name in tracked}
    result=unittest.TextTestRunner(verbosity=2).run(unittest.defaultTestLoader.loadTestsFromTestCase(ExitRetirementTests))
    after={name:p.sha((ROOT/name).read_bytes()) for name in tracked}
    receipt=dict(schema='e5-process-exit-retirement-raw-negative-tests-v1',status='PASS' if result.wasSuccessful() and before==after else 'FAIL',
                 tests=result.testsRun,failures=len(result.failures),errors=len(result.errors),original_files_unchanged=before==after,
                 original_inputs_sha256=before,checker_sha256=p.sha(Path(p.__file__).read_bytes()),GPU_or_WSL_executed=False)
    Path(__file__).with_name('e5-process-exit-retirement-raw-negative-tests-v1.json').write_text(json.dumps(receipt,indent=2)+'\n')
    raise SystemExit(0 if receipt['status']=='PASS' else 1)

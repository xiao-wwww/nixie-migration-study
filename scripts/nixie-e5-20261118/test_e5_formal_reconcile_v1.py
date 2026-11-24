"""Small integrity/denominator fixtures; never an experiment approval."""
import hashlib
import json
from pathlib import Path
import tempfile
import unittest
import e5_formal_reconcile_v1 as m

def digest(raw):return hashlib.sha256(raw).hexdigest()
def save(path,value):
    path.parent.mkdir(parents=True,exist_ok=True)
    raw=json.dumps(value).encode();path.write_bytes(raw);return digest(raw)

class ReconciliationTests(unittest.TestCase):
    def test_duplicate_metadata_and_payload_bindings_read_once(self):
        with tempfile.TemporaryDirectory() as tmp:
            path=Path(tmp)/'metadata.json';raw=b'{"status":"PASS"}';path.write_bytes(raw)
            inputs=m.Inputs();inputs.bind(path,digest(raw),'prior raw');inputs.read(path,digest(raw),'whole');inputs.read(path,digest(raw),'startup')
            report=inputs.verify_all()
            self.assertEqual((report['status'],report['unique_files'],report['bytes_read']),('PASS',1,len(raw)))
            self.assertEqual(set(report['files'][0]['sources']),{'prior raw','whole','startup'})

    def test_conflicting_approved_hashes_cannot_be_deduplicated_away(self):
        with tempfile.TemporaryDirectory() as tmp:
            path=Path(tmp)/'one';inputs=m.Inputs();inputs.bind(path,'1'*64)
            with self.assertRaisesRegex(ValueError,'Contradictory frozen hashes'):inputs.bind(path,'2'*64)

    def test_metadata_change_after_join_fails_final_integrity(self):
        with tempfile.TemporaryDirectory() as tmp:
            path=Path(tmp)/'metadata.json';path.write_text('{}',encoding='utf-8');inputs=m.Inputs();inputs.read(path)
            path.write_text('{"changed":true}',encoding='utf-8')
            self.assertEqual(inputs.verify_all()['status'],'FAIL')

    def test_one_streaming_pass_reports_wrong_payload_hash(self):
        with tempfile.TemporaryDirectory() as tmp:
            path=Path(tmp)/'payload';path.write_bytes(b'actual');inputs=m.Inputs();inputs.bind(path,digest(b'other'))
            report=inputs.verify_all();self.assertEqual(report['status'],'FAIL');self.assertEqual(report['bytes_read'],6)

    def test_missing_prior_raw_file_cannot_pass(self):
        with tempfile.TemporaryDirectory() as tmp:
            inputs=m.Inputs();inputs.bind(Path(tmp)/'missing','1'*64)
            self.assertEqual(inputs.verify_all()['status'],'FAIL')

    def test_report_input_must_stay_in_original_case(self):
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaisesRegex(ValueError,'escapes'):
                m.Inputs().report_inputs(Path(tmp)/'case',{'inputs_sha256':{'../other':'1'*64}},'case')

    def test_nested_numerical_protocol_and_preload_inputs_keep_correct_roots(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)/'case';preload=Path(tmp)/'preload';root.mkdir();preload.mkdir()
            for directory,names in ((root,('top','logits','protocol')),(preload,('top','restore'))):
                for name in names:(directory/name).write_bytes(name.encode())
            report={'inputs_sha256':{'top':digest(b'top')},'gates':{
                'numerical_A':{'inputs_sha256':{'logits':digest(b'logits')}},
                'protocol':{'inputs_sha256':{'protocol':digest(b'protocol')}},
                'preload':{'inputs_sha256':{'top':digest(b'top')},'gates':{'restore_schedule':{'inputs_sha256':{'restore':digest(b'restore')}}}}}}
            inputs=m.Inputs();inputs.report_tree(root,report,'whole',preload);result=inputs.verify_all()
            self.assertEqual((result['status'],result['unique_files']),('PASS',5))
            self.assertIn(str((preload/'restore').resolve()),inputs.expected)
            self.assertNotIn(str((root/'restore').resolve()),inputs.expected)

    def case_fixture(self,tmp,started):
        base=Path(tmp);root=base/'e5-cohort-formal-r1-steady-wait-01';cid='e5-formal-r1-steady-wait';profile='1'*64
        case=dict(case_id=cid,ordinal=1,repeat=1,arrival='steady',strategy='wait',root='/home/biubiu/nixie-experiments/'+root.name,mirror_root=m.runtime(root),profile_sha256=profile)
        leaf=dict(raw_validation_receipt={'checker_sha256':'2'*64},identity={'script_sha256':{'controller':'3'*64}},profiles={'steady':{'cpu_preload':{'sha256':'4'*64}}})
        freeze=dict(formal_manifest_sha256=m.MANIFEST_SHA,formal_gates_sha256=m.LEAF_SHA,formal_case_id=cid,formal_raw_adapter_sha256='2'*64,profile_sha256=profile,script_sha256={'controller':'3'*64},preload_gate_sha256='4'*64)
        frozen_sha=save(base/'freeze.json',freeze)
        launch=dict(schema='e5-explicit-launch-v1',phase='formal',formal_case_id=cid,case_name=root.name,arrival='steady',strategy='wait',repeat=1,execution_ledger='e5-formal-execution-ledger-01',bindings={'input_freeze':{'file':'freeze.json','sha256':frozen_sha},'formal_manifest':{'file':'manifest.json','sha256':m.MANIFEST_SHA},'formal_gates':{'file':'gates.json','sha256':m.LEAF_SHA}})
        save(base/(root.name+'-launch-v1.json'),launch)
        if started:
            save(root/'completion.json',dict(status='FAIL',resource_status='FAIL',cleanup={'status':'PASS'}))
            (base/(root.name+'-outer-launch-v1.jsonl')).write_text('{"launch_called":true}\n',encoding='utf-8')
        return case,{'execution_ledger_root':m.runtime(base/'e5-formal-execution-ledger-01')},leaf

    def test_known_early_failure_dominates_missing_later_reports(self):
        with tempfile.TemporaryDirectory() as tmp:
            previous=m.HERE;m.HERE=Path(tmp)
            try:
                case,manifest,leaf=self.case_fixture(tmp,True)
                row=m.inspect_case(case,manifest,leaf,{},m.Inputs())
                self.assertEqual(row['status'],'FAIL');self.assertTrue(row['attempted']);self.assertTrue(row['missing']);self.assertEqual(row['errors'],[])
            finally:m.HERE=previous

    def test_absent_case_stays_in_denominator_as_unexecuted(self):
        with tempfile.TemporaryDirectory() as tmp:
            previous=m.HERE;m.HERE=Path(tmp)
            try:
                case,manifest,leaf=self.case_fixture(tmp,False)
                row=m.inspect_case(case,manifest,leaf,{},m.Inputs())
                self.assertEqual(row['status'],'UNEXECUTED');self.assertFalse(row['attempted']);self.assertEqual(row['errors'],[])
            finally:m.HERE=previous

    def test_missing_preparation_is_not_a_started_workload_failure(self):
        with tempfile.TemporaryDirectory() as tmp:
            previous=m.HERE;m.HERE=Path(tmp)
            try:
                case,manifest,leaf=self.case_fixture(tmp,False)
                (Path(tmp)/(Path(case['root']).name+'-launch-v1.json')).unlink()
                row=m.inspect_case(case,manifest,leaf,{},m.Inputs())
                self.assertEqual(row['status'],'UNEXECUTED');self.assertFalse(row['attempted']);self.assertTrue(row['preparation_missing'])
            finally:m.HERE=previous

if __name__=='__main__':unittest.main()

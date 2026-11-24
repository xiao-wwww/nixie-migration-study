import importlib.util,json,tempfile,unittest
from pathlib import Path
HERE=Path(__file__).resolve().parent
s=importlib.util.spec_from_file_location('gate_inputs',HERE/'e5_batch03_gate_inputs_v1.py')
m=importlib.util.module_from_spec(s);s.loader.exec_module(m)
class LeafBoundaries(unittest.TestCase):
    def test_frozen_dependency_bytes(self):
        for name,digest in ((m.RAW,m.RAW_SHA),(m.BUILDER,m.BUILDER_SHA),(m.PLAN,m.PLAN_SHA),(m.AMENDMENT,m.AMENDMENT_SHA)):
            self.assertEqual(m.sha(HERE/name),digest)
    def test_local_runtime_roundtrip(self):
        self.assertEqual(m.local(m.runtime(HERE)).resolve(),HERE)
    def test_prior_output_preserved(self):
        with tempfile.TemporaryDirectory() as d:
            out=Path(d)/'leaf.json';out.write_text('prior evidence')
            with self.assertRaises(ValueError):m.freeze_leaf('missing','missing',out)
            self.assertEqual(out.read_text(),'prior evidence')
    def test_failed_raw_receipt_cannot_write_leaf(self):
        with tempfile.TemporaryDirectory() as d:
            p=Path(d)/'spec.json';p.write_text('{}');r=Path(d)/'receipt.json';r.write_text(json.dumps(dict(status='FAIL')))
            out=Path(d)/'leaf.json'
            with self.assertRaises(ValueError):m.freeze_leaf(p,r,out)
            self.assertFalse(out.exists())
    def test_wrong_raw_checker_cannot_write_leaf(self):
        with tempfile.TemporaryDirectory() as d:
            p=Path(d)/'spec.json';p.write_text('{}');r=Path(d)/'receipt.json';r.write_text(json.dumps(dict(status='PASS',checker_sha256='0'*64)))
            out=Path(d)/'leaf.json'
            with self.assertRaises(ValueError):m.freeze_leaf(p,r,out)
            self.assertFalse(out.exists())
if __name__=='__main__':unittest.main()

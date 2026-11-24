import copy
import hashlib
import json
from pathlib import Path
import tempfile
import unittest

from validate_capacity import compare_numerical, storage_inventory, resource_evidence, solo_catalog


def completion():
    losses=[2.0,1.0]
    return dict(seed=41,width=1,batch=128,steps=2,effective_samples=256,evaluation_samples=2048,
                initial_state_sha256='a'*64,final_state_sha256='b'*64,test_accuracy=.9,
                loss_sha256=hashlib.sha256(json.dumps(losses).encode()).hexdigest()), losses


def states():
    sizes=[784*4,4,4,4,10*4,10*4]
    rows=[];ptr=4096
    for prefix,repeats in [('parameter',1),('gradient',1),('optimizer',2)]:
        for index,size in enumerate(sizes):
            for rep in range(repeats):
                rows.append(dict(name=f'{prefix}.{index}.{rep}',ptr=ptr,bytes=size));ptr+=size+128
    return [dict(event='storage_manifest',phase='after_first_optimizer_step',monotonic_ns=100,storages=rows)]


class CapacityEvidenceTests(unittest.TestCase):
    def test_solo_screening_alias_is_explicit_and_one_job_only(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp);value,_=completion()
            for name,policy,jobs,backend,workers in [
                    ('solo','solo',1,'native',{'train0':value}),
                    ('alias','native-solo-screening',1,'native',{'train0':value}),
                    ('pair_alias','native-solo-screening',2,'native',{'train0':value,'train1':value}),
                    ('bad_count','native-solo-screening',1,'native',{'train0':value,'train1':value}),
                    ('unknown','native-solo-other',1,'native',{'train0':value}),
                    ('nixie','solo',1,'nixie',{'train0':value})]:
                d=root/name;d.mkdir()
                (d/'metadata.json').write_text(json.dumps(dict(policy=policy,jobs=jobs,backend=backend,worker_sha256='w')))
                (d/'results.json').write_text(json.dumps(dict(status='PASS',workers=workers)))
            catalog=solo_catalog(root)
            self.assertEqual({r[0].name for refs in catalog.values() for r in refs},{'solo','alias'})

    def test_exact_output_and_all_losses_pass(self):
        a,loss=completion();self.assertEqual(compare_numerical(a,copy.deepcopy(a),loss,list(loss))['status'],'PASS')

    def test_final_hash_alone_cannot_mask_trajectory_change(self):
        a,loss=completion();b=copy.deepcopy(a);changed=[2.1,1.0]
        b['loss_sha256']=hashlib.sha256(json.dumps(changed).encode()).hexdigest()
        self.assertEqual(compare_numerical(a,b,loss,changed)['status'],'FAIL')

    def test_wrong_seed_reference_rejected(self):
        a,loss=completion();b=dict(a,seed=42)
        self.assertIn('seed differs from solo',compare_numerical(a,b,loss,loss)['errors'])

    def test_omitted_loss_and_stale_digest_rejected(self):
        a,loss=completion();r=compare_numerical(a,a,loss,loss[:1])
        self.assertEqual(r['status'],'FAIL');self.assertGreaterEqual(len(r['errors']),2)

    def test_nonfinite_loss_rejected(self):
        a,loss=completion();self.assertEqual(compare_numerical(a,a,loss,[2.0,float('nan')])['status'],'FAIL')

    def test_all_actual_state_categories_required(self):
        rows=states();result=storage_inventory(rows,1)
        self.assertEqual(result['status'],'PASS');self.assertEqual(result['unique_storage_bytes'],807*16)
        rows[0]['storages']=[v for v in rows[0]['storages'] if not v['name'].startswith('optimizer.')]
        self.assertEqual(storage_inventory(rows,1)['status'],'FAIL')

    def test_duplicate_or_alias_storages_are_not_extra_capacity(self):
        rows=states();rows[0]['storages'][1]['ptr']=rows[0]['storages'][0]['ptr']
        self.assertEqual(storage_inventory(rows,1)['status'],'FAIL')

    def test_wrong_recorded_size_rejected(self):
        rows=states();rows[0]['storages'][0]['bytes']+=4
        self.assertEqual(storage_inventory(rows,1)['status'],'FAIL')

    def test_physical_low_watermark_uses_independent_sampler(self):
        with tempfile.TemporaryDirectory() as tmp:
            d=Path(tmp);meta=dict(gpu_floor_bytes=100,ram_floor_bytes=200,resources_before=dict(gpu_free_bytes=1000))
            result=dict(resource_samples=[dict(monotonic_ns=1,gpu_free_bytes=300,mem_available_bytes=500)])
            raw=dict(monotonic_ns=2,gpus=[dict(index=0,free_bytes=99,total_bytes=1200)],meminfo=dict(values=dict(MemAvailable=500)))
            (d/'samples.jsonl').write_text(json.dumps(raw)+'\n')
            check=resource_evidence(d,meta,result)
            self.assertEqual(check['status'],'FAIL');self.assertEqual(check['min_gpu_free_bytes'],99)

    def test_no_samples_is_not_safe_success(self):
        with tempfile.TemporaryDirectory() as tmp:
            meta=dict(gpu_floor_bytes=100,ram_floor_bytes=200,resources_before=dict(gpu_free_bytes=1000))
            self.assertEqual(resource_evidence(Path(tmp),meta,{})['status'],'FAIL')


if __name__=='__main__':unittest.main()

import copy
import json
from pathlib import Path
import tempfile
import threading
import time
import unittest

from run_mixed_capacity import (arrival_design,publish_arrivals,
                                should_set_batch_priority,require_training_priorities,
                                runtime_configuration_error)
from validate_mixed_capacity import foreground_checks,llm_outputs


class MixedCapacityTests(unittest.TestCase):
    def test_temporal_hybrid_require_same_cap_and_their_exact_active_limit(self):
        one=dict(global_residency_budget_bytes=4096*1024**2,hybrid_max_active=1)
        two=dict(one,hybrid_max_active=2)
        self.assertIsNone(runtime_configuration_error('temporal',one,4096))
        self.assertIsNone(runtime_configuration_error('hybrid',two,4096))
        self.assertIsNotNone(runtime_configuration_error('hybrid',one,4096))
        self.assertIsNotNone(runtime_configuration_error('temporal',two,4096))
        self.assertIsNotNone(runtime_configuration_error('temporal',one,2048))
        self.assertIsNone(runtime_configuration_error('native-admission',{},4096))

    def test_priority_waits_until_first_cuda_layer_then_is_required_before_training(self):
        configured={'llm'}
        self.assertFalse(should_set_batch_priority(1,'train0',configured))
        self.assertTrue(should_set_batch_priority(2,'train0',configured))
        require_training_priorities(1,'train0',configured)
        with self.assertRaises(RuntimeError):require_training_priorities(4,'train0',configured)
        configured.add('train0')
        self.assertFalse(should_set_batch_priority(3,'train0',configured))
        require_training_priorities(4,'train0',configured)
        with self.assertRaises(RuntimeError):require_training_priorities(4,'train1',configured)
        with self.assertRaises(RuntimeError):require_training_priorities(4,'train0',{'train0'})

    def test_uniform_and_burst_preserve_fixed_denominator_and_prompts(self):
        uniform=arrival_design(8,'uniform',20); burst=arrival_design(8,'burst',20)
        self.assertEqual([r['offset_ns'] for r in uniform],list(range(0,160_000_000,20_000_000)))
        self.assertEqual([r['offset_ns'] for r in burst],[0]*4+[20_000_000]*4)
        self.assertEqual([(r['request_id'],r['prompt_id']) for r in uniform],[(r['request_id'],r['prompt_id']) for r in burst])

    def test_arrival_horizon_is_bounded_by_existing_worker(self):
        for args in [(0,'uniform',100),(97,'uniform',100),(24,'unknown',100),(96,'uniform',1000)]:
            with self.assertRaises(ValueError): arrival_design(*args)

    def test_publisher_retains_scheduled_clock_and_actual_visibility(self):
        with tempfile.TemporaryDirectory() as tmp:
            d=Path(tmp); epoch=time.monotonic_ns()-20_000_000; design=arrival_design(2,'uniform',10)
            outcome={'emitted':0}; publish_arrivals(d,design,epoch,threading.Event(),outcome)
            rows=[json.loads(r) for r in (d/'arrivals.jsonl').read_text().splitlines()]
            self.assertEqual(outcome['emitted'],2)
            self.assertEqual([r['arrival_ns'] for r in rows],[epoch,epoch+10_000_000])
            self.assertTrue(all(r['emitted_ns']>=r['scheduled_ns']==r['arrival_ns'] for r in rows))

    def fixture(self):
        epoch=1000; design=arrival_design(1); arrival=dict(request_id=0,prompt_id=0,scheduled_ns=epoch,arrival_ns=epoch,emitted_ns=1001)
        stamps=list(range(1010,1026)); request=dict(event='request_done',**arrival,service_start_ns=1002,done_ns=1030,
            token_timestamps_ns=stamps,generated_token_ids=list(range(16)),full_logits_sha256_each_token=['a'*64]*16,
            output_tokens=16,ttft_ms=10/1e6,tpot_ms=15/15e6,e2e_ms=30/1e6,queue_ms=2/1e6)
        result=dict(event='complete',success=True,completed=1,requests=[request])
        return result,[request,result],[arrival],design,epoch,1

    def test_complete_token_evidence_and_raw_clocks_pass(self):
        self.assertEqual(foreground_checks(*self.fixture())['status'],'PASS')

    def test_changed_external_arrival_is_not_service_latency(self):
        fixture=list(self.fixture()); fixture[2]=copy.deepcopy(fixture[2]);fixture[2][0]['arrival_ns']=1002
        self.assertEqual(foreground_checks(*fixture)['status'],'FAIL')

    def test_missing_tokens_or_fabricated_latency_fail(self):
        for mutation in ['tokens','latency']:
            fixture=list(copy.deepcopy(self.fixture())); request=fixture[0]['requests'][0]
            if mutation=='tokens': request['generated_token_ids'].pop()
            else: request['ttft_ms']=0
            fixture[1]=[request,fixture[0]]
            self.assertEqual(foreground_checks(*fixture)['status'],'FAIL')

    def test_full_logits_change_changes_numerical_comparison(self):
        result=self.fixture()[0]; candidate=copy.deepcopy(result)
        candidate['requests'][0]['full_logits_sha256_each_token'][7]='b'*64
        self.assertNotEqual(llm_outputs(result),llm_outputs(candidate))

    def test_truncated_design_or_duplicate_request_cannot_shrink_denominator(self):
        fixture=list(self.fixture());fixture[3]=[]
        self.assertEqual(foreground_checks(*fixture)['status'],'FAIL')
        fixture=list(copy.deepcopy(self.fixture()));fixture[2].append(fixture[2][0])
        self.assertEqual(foreground_checks(*fixture)['status'],'FAIL')


if __name__=='__main__': unittest.main()

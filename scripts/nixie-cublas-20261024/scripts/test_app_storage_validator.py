"""CPU-only adversarial address/generation attribution tests; no real GPU data."""
import copy
import unittest
from validate_app_storage import validate_storage_records


def fixture(fragmented=False):
    maps=[dict(event_type='allocation_map',source='sidecar',pid=101,monotonic_ns=1,
               allocation_id='1<1>',base=1000,bytes=100)]
    if fragmented:
        maps[0]['bytes']=50
        maps.append(dict(maps[0],allocation_id='2<1>',base=1050,monotonic_ns=2))
    manifest=dict(event='storage_manifest',kind='train',pid=101,monotonic_ns=10,phase='ready',
                  storages=[dict(name='parameter.weight',ptr=1020,bytes=60),
                            dict(name='optimizer.0.exp_avg',ptr=1080,bytes=20)])
    complete=dict(event='complete',kind='train',pid=101,monotonic_ns=100,success=True)
    tasks={101:maps+[manifest,complete]};events=[]
    stamp=20
    for direction in [('gpu','shm'),('shm','gpu')]:
        for m in maps:
            common=dict(pid=101,allocation_id=m['allocation_id'],source=direction[0],destination=direction[1])
            events.extend([dict(common,event_type='migration_start',monotonic_ns=stamp,planned_bytes=m['bytes']),
                           dict(common,event_type='migration_end',monotonic_ns=stamp+1,bytes=m['bytes'],success=True)])
            stamp+=3
    return tasks,events


class StorageAttributionTests(unittest.TestCase):
    def check(self,tasks,events):
        before=copy.deepcopy((tasks,events));result=validate_storage_records(tasks,events)
        self.assertEqual((tasks,events),before)
        return result

    def test_full_handles_cover_parameter_and_optimizer(self):
        result=self.check(*fixture());self.assertEqual(result['status'],'PASS',result)
        self.assertEqual(result['state_attributed_full_handle_transfer_bytes'],200)

    def test_zero_migration_is_inconclusive(self):
        tasks,_=fixture();self.assertEqual(self.check(tasks,[])['status'],'INCONCLUSIVE')

    def test_fragmented_storage_requires_all_fragments(self):
        tasks,events=fixture(True)
        result=self.check(tasks,events);self.assertEqual(result['status'],'PASS',result)
        parameter=result['applications']['101']['storage_instances'][0]
        self.assertEqual(parameter['coverage']['gpu->shm']['unique_storage_bytes_covered'],60)
        self.assertFalse(parameter['matched_migrations'][0]['whole_storage_in_this_transfer'])

    def test_one_fragment_only_does_not_become_full(self):
        tasks,events=fixture(True);events=[e for e in events if e['allocation_id']=='1<1>']
        result=self.check(tasks,events);self.assertEqual(result['status'],'INCONCLUSIVE')
        self.assertEqual(result['applications']['101']['storage_instances'][0]['coverage']['gpu->shm']['unique_storage_bytes_covered'],30)

    def test_generation_reuse_invalidates_old_snapshot(self):
        tasks,events=fixture();tasks[101].append(dict(tasks[101][0],allocation_id='1<2>',monotonic_ns=15))
        self.assertEqual(self.check(tasks,events)['status'],'INCONCLUSIVE')

    def test_reused_address_new_generation_not_attributed_to_old_storage(self):
        tasks,events=fixture();tasks[101].append(dict(tasks[101][0],allocation_id='1<2>',monotonic_ns=15))
        for e in events:e['allocation_id']='1<2>'
        self.assertEqual(self.check(tasks,events)['status'],'INCONCLUSIVE')

    def test_new_manifest_after_reuse_allows_new_observation(self):
        tasks,events=fixture();tasks[101].append(dict(tasks[101][0],allocation_id='1<2>',monotonic_ns=15))
        tasks[101].append(dict(tasks[101][1],monotonic_ns=16,phase='new_observation'))
        for e in events:e['allocation_id']='1<2>'
        self.assertEqual(self.check(tasks,events)['status'],'PASS')

    def test_new_overlapping_partial_map_conservatively_invalidates(self):
        tasks,events=fixture();tasks[101].append(dict(tasks[101][0],allocation_id='2<1>',base=1090,bytes=10,monotonic_ns=15))
        self.assertEqual(self.check(tasks,events)['status'],'INCONCLUSIVE')

    def test_manifest_must_precede_copy(self):
        tasks,events=fixture();tasks[101][1]['monotonic_ns']=50
        self.assertEqual(self.check(tasks,events)['status'],'INCONCLUSIVE')

    def test_invalidation_excludes_later_transfers(self):
        tasks,events=fixture();tasks[101].append(dict(event='storage_invalidate',pid=101,kind='train',monotonic_ns=15))
        self.assertEqual(self.check(tasks,events)['status'],'INCONCLUSIVE')

    def test_lifetimes_cannot_combine_opposite_directions(self):
        tasks,events=fixture();tasks[101].append(dict(event='storage_invalidate',pid=101,kind='train',monotonic_ns=22))
        tasks[101].append(dict(tasks[101][1],monotonic_ns=23,phase='new_lifetime'))
        self.assertEqual(self.check(tasks,events)['status'],'INCONCLUSIVE')

    def test_positive_partial_handle_copy_has_unknown_tensor_range(self):
        tasks,events=fixture()
        for e in events:
            if e['event_type']=='migration_end':e['bytes']=50
        result=self.check(tasks,events);self.assertEqual(result['status'],'INCONCLUSIVE')
        self.assertEqual(result['state_attributed_operations'],0)
        self.assertEqual(len(result['partial_handle_transfers_without_offset']),2)

    def test_unmatched_start_is_fail(self):
        tasks,events=fixture();events.pop()
        self.assertEqual(self.check(tasks,events)['status'],'FAIL')

    def test_migration_after_completion_excluded(self):
        tasks,events=fixture()
        for e in events:e['monotonic_ns']+=100
        self.assertEqual(self.check(tasks,events)['status'],'INCONCLUSIVE')


if __name__=='__main__':unittest.main()

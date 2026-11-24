from pathlib import Path
p=Path('/home/biubiu/Nixie/src/daemon/src/runtime/migration/execution.rs')
t=p.read_text()
line='''            migration_event("end", &buffer_id, "shm", "gpu", event_start, None, Some(false), Some(&error.to_string()));
'''
assert t.count(line)==1
t=t.replace(line,'')
marker='''            migration_failure(format!("H2D RPC failed for live destination {}: {}", buffer_id.pid, error));'''
assert t.count(marker)==1
t=t.replace(marker,line+marker)
marker='    struct TestBuffers {'
assert t.count(marker)==1 and 'fn checked_uncertain_dma_keeps_shm_guard' not in t
t=t.replace(marker,Path(__file__).with_name('checked_pin_guard_test.rs.txt').read_text()+'\n'+marker)
p.write_text(t)
print('H2D_TEARDOWN_LOG_AND_CPU_PIN_GUARD_TEST_ADDED')

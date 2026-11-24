from pathlib import Path
import os, subprocess
repo=Path('/home/biubiu/Nixie');p=repo/'src/daemon/src/runtime/migration/execution.rs';t=p.read_text()
def change(old,new):
    global t
    assert t.count(old)==1,(t.count(old),old[:100])
    t=t.replace(old,new)
helper='''
enum ShmWorkerEvent {
    Cancelled,
    Buffer(Option<(BufferId, BufferLocation, bool)>),
    Space(Option<ShmBufferRequest>),
}

async fn next_shm_worker_event(
    wait_for_buffers: bool, wait_for_space: bool,
    out_data_ready_rx: &mut OutDataReadyRx,
    req_for_shm_rx: &mut RequestForSpaceRx,
    cancel_rx: &mut watch::Receiver<bool>,
) -> ShmWorkerEvent {
    // Guards come from one snapshot shared with the caller's completion check.
    // A channel closing after that snapshot must remain enabled here: recv()
    // then returns None and the caller can observe completion next iteration.
    tokio::select! {
        biased;
        _ = cancel_rx.changed() => ShmWorkerEvent::Cancelled,
        result = out_data_ready_rx.recv(), if wait_for_buffers => ShmWorkerEvent::Buffer(result),
        result = req_for_shm_rx.listen(), if wait_for_space => ShmWorkerEvent::Space(result),
    }
}

'''
marker='''#[allow(clippy::too_many_arguments)]
pub(super) async fn shm_to_backend_transfer('''
change(marker,helper+marker)
change('''    while !(next_shm_handling.is_empty() && req_for_shm_rx.is_closed()) {
        if !*cancel_rx.borrow() {
            migration_failure("SHM backend cancelled before next operation"); break;
        }
        if next_shm_handling''','''    loop {
        if !*cancel_rx.borrow() {
            migration_failure("SHM backend cancelled before next operation"); break;
        }
        let wait_for_buffers = !next_shm_handling.is_empty();
        let wait_for_space = !req_for_shm_rx.is_closed();
        if !wait_for_buffers && !wait_for_space { break; }
        if next_shm_handling''')
change('''        tokio::select! {
            biased;
            _ = cancel_rx.changed() => {
                migration_failure("SHM to backend migration cancelled before completion");''','''        match next_shm_worker_event(wait_for_buffers, wait_for_space,
            &mut out_data_ready_rx, &mut req_for_shm_rx, &mut cancel_rx).await {
            ShmWorkerEvent::Cancelled => {
                migration_failure("SHM to backend migration cancelled before completion");''')
change('''            res = out_data_ready_rx.recv(), if !next_shm_handling.is_empty() => {''','''            ShmWorkerEvent::Buffer(res) => {''')
change('''            res = req_for_shm_rx.listen(), if !req_for_shm_rx.is_closed() => {''','''            ShmWorkerEvent::Space(res) => {''')
tests='''
    #[tokio::test]
    async fn shm_worker_channel_closes_between_snapshot_and_wait_without_stalling() {
        let (_out, mut out_rx) = create_out_data_ready_channel(&[], HashMap::new());
        let (space_tx, mut space_rx) = create_request_for_space_channel();
        let (_cancel_tx, mut cancel_rx) = watch::channel(true);
        let wait_for_space = !space_rx.is_closed();
        assert!(wait_for_space);
        // Reproduce the real interleaving deterministically: the last producer
        // disappears after the completion snapshot and before select is polled.
        drop(space_tx);
        assert!(space_rx.is_closed());
        let event = tokio::time::timeout(Duration::from_millis(200),
            next_shm_worker_event(false, wait_for_space, &mut out_rx, &mut space_rx, &mut cancel_rx))
            .await.expect("closed request channel must wake the empty-plan worker");
        assert!(matches!(event, ShmWorkerEvent::Space(None)));
    }

    #[tokio::test]
    async fn shm_worker_empty_plan_finishes_after_last_reservation_producer_drops() {
        let env = TestBuffers::new();
        let (_out, out_rx) = create_out_data_ready_channel(&[], HashMap::new());
        let (space_tx, space_rx) = create_request_for_space_channel();
        let (_cancel_tx, cancel_rx) = watch::channel(true);
        let mut worker = Box::pin(shm_to_backend_transfer(HashSet::new(), HashMap::new(), out_rx,
            env.data.shm.clone(), env.data.hostmem.clone(), env.data.storage.clone(), space_rx, cancel_rx));
        assert!(futures::poll!(&mut worker).is_pending());
        drop(space_tx);
        tokio::time::timeout(Duration::from_millis(500), worker).await
            .expect("restore-only migration must not wait for a cancellation deadline");
    }

'''
change('    struct TestBuffers {',tests+'    struct TestBuffers {')
p.write_text(t)
env=dict(os.environ,CUDARC_CUDA_VERSION='12080',RUSTFLAGS='-L native=/usr/lib/wsl/lib',LD_LIBRARY_PATH='/usr/lib/wsl/lib')
log=Path(__file__).parent.parent/'review/shm-channel-close-regression.log'
argv=['/home/biubiu/.cargo/bin/cargo','test','--locked','-p','nixie','--bin','nixie','-j','2','runtime::migration::','--','--nocapture']
with log.open('w') as handle:
    handle.write('CPU/backend migration tests only: '+repr(argv)+'\n');handle.flush()
    result=subprocess.run(argv,cwd=repo,env=env,stdout=handle,stderr=subprocess.STDOUT,timeout=90)
print(log.read_text())
print('SOURCE_FROZEN_CPU_TEST_EXIT',result.returncode)
raise SystemExit(result.returncode)

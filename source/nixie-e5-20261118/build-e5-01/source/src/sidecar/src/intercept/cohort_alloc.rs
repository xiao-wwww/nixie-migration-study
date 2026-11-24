//! E5-only transactional VMM allocation; old allocation behavior is untouched.
use super::*;
use nixie_common::cohort::Handle;
use crate::schedule::cohort as credit;
use cudarc::driver::sys::cudaError_enum::{CUDA_SUCCESS,CUDA_ERROR_OUT_OF_MEMORY,CUDA_ERROR_NOT_SUPPORTED,CUDA_ERROR_INVALID_VALUE};

#[derive(Clone,Debug)]
struct Chunk {addr:u64,bytes:usize,handle:Option<u64>,mapped:bool}
trait Driver {
    fn reserve(&mut self,bytes:usize)->Result<u64,cudaError_enum>;
    fn create(&mut self,bytes:usize)->Result<u64,cudaError_enum>;
    fn map(&mut self,address:u64,bytes:usize,handle:u64)->Result<(),cudaError_enum>;
    fn access(&mut self,address:u64,bytes:usize)->Result<(),cudaError_enum>;
    fn unmap(&mut self,address:u64,bytes:usize)->Result<(),cudaError_enum>;
    fn release(&mut self,handle:u64)->Result<(),cudaError_enum>;
    fn release_va(&mut self,address:u64,bytes:usize)->Result<(),cudaError_enum>;
}
struct CudaDriver {device:i32}
fn checked(result:cudaError_enum)->Result<(),cudaError_enum> {if result==CUDA_SUCCESS {Ok(())}else{Err(result)}}
impl Driver for CudaDriver {
    fn reserve(&mut self,bytes:usize)->Result<u64,cudaError_enum> {
        let mut address=0;checked(unsafe{cu_api::cuMemAddressReserve(&mut address,bytes,MIN_ALLOCATION_SIZE,0,0)})?;Ok(address)
    }
    fn create(&mut self,bytes:usize)->Result<u64,cudaError_enum> {
        let mut handle=0;let prop=crate::memory::default_alloc_prop(self.device);
        checked(unsafe{cu_api::cuMemCreate(&mut handle,bytes,&prop,0)})?;Ok(handle)
    }
    fn map(&mut self,address:u64,bytes:usize,handle:u64)->Result<(),cudaError_enum> {checked(unsafe{cu_api::cuMemMap(address,bytes,0,handle,0)})}
    fn access(&mut self,address:u64,bytes:usize)->Result<(),cudaError_enum> {
        let desc=crate::memory::default_access_desc(self.device);checked(unsafe{cu_api::cuMemSetAccess(address,bytes,&desc,1)})
    }
    fn unmap(&mut self,address:u64,bytes:usize)->Result<(),cudaError_enum> {checked(unsafe{cu_api::cuMemUnmap(address,bytes)})}
    fn release(&mut self,handle:u64)->Result<(),cudaError_enum> {checked(unsafe{cu_api::cuMemRelease(handle)})}
    fn release_va(&mut self,address:u64,bytes:usize)->Result<(),cudaError_enum> {checked(unsafe{cudarc::driver::sys::cuMemAddressFree(address,bytes)})}
}

/// Every successful stage is remembered so rollback never unmaps an unmapped
/// chunk or loses a created physical handle. Cleanup failure remains explicit.
struct Transaction {address:Option<u64>,bytes:usize,chunks:Vec<Chunk>}
impl Transaction {
    fn new(bytes:usize)->Self {Self{address:None,bytes,chunks:Vec::new()}}
    fn populate<D:Driver>(&mut self,driver:&mut D,chunk_limit:usize)->Result<(),cudaError_enum> {
        let address=driver.reserve(self.bytes)?;self.address=Some(address);
        let mut remaining=self.bytes;let mut current=address;
        while remaining>0 {
            let bytes=remaining.min(chunk_limit);self.chunks.push(Chunk{addr:current,bytes,handle:None,mapped:false});
            let chunk=self.chunks.last_mut().unwrap();chunk.handle=Some(driver.create(bytes)?);
            driver.map(current,bytes,chunk.handle.unwrap())?;chunk.mapped=true;driver.access(current,bytes)?;
            current+=bytes as u64;remaining-=bytes;
        } Ok(())
    }
    fn rollback<D:Driver>(&mut self,driver:&mut D)->Result<(),cudaError_enum> {
        let mut failure=None;
        for chunk in self.chunks.iter_mut().rev() {
            if chunk.mapped {
                match driver.unmap(chunk.addr,chunk.bytes) {Ok(())=>chunk.mapped=false,Err(e)=>{failure=Some(e);continue;}}
            }
            if let Some(handle)=chunk.handle {
                match driver.release(handle) {Ok(())=>chunk.handle=None,Err(e)=>failure=Some(e)}
            }
        }
        if failure.is_none() {
            if let Some(address)=self.address {driver.release_va(address,self.bytes)?;self.address=None;}
            Ok(())
        }else{Err(failure.unwrap())}
    }
}

#[derive(Default)]
struct Installed {
    pointer:u64,indices:Vec<std::num::NonZeroU32>,handles:Vec<Handle>,entry_index:Option<usize>,tracker_inserted:bool,
}
/// Shared by the actual allocation path and CPU failure fixtures. Test failures
/// use real HandleList/ShmVec/AllocTracker/CreditLedger rejection branches.
fn install_metadata(
    table:&mut nixie_common::shm::AllocationTable,tx:&Transaction,requested_bytes:usize,
    tracker:&crate::memory::AllocTracker,installed:&mut Installed,
    mut commit_credit:impl FnMut(u64,Vec<Handle>)->Result<(),String>,
)->Result<(),String> {
    let address=tx.address.ok_or("E5 transaction has no VA")?;installed.pointer=address;let mut previous=None;
    for chunk in &tx.chunks {
        let id=table.handle_list.allocate_handle(chunk.addr,chunk.bytes).ok_or("E5 handle table exhausted")?;
        installed.indices.push(id.idx);
        let h=table.handle_list.get_handle_mut(id).ok_or("E5 allocated handle absent")?;
        h.cu_handle=chunk.handle;h.on_gpu=true;h.next_handle_idx=previous;previous=Some(id.idx);
        installed.handles.push(Handle{idx:id.idx.get(),generation:id.alloc_generation,bytes:chunk.bytes as u64});
    }
    let last=installed.handles.last().ok_or("E5 allocation has no physical handles")?;
    let entry=AllocationEntry{addr:address,len:tx.bytes,handle_idx:PhysicalMemoryHandleId::new(last.generation,previous.unwrap())};
    installed.entry_index=Some(table.entry.push(entry).map_err(|_|"E5 allocation table entry exhausted")?);
    if tracker.find_exact(address).is_some() {return Err("E5 storage tracker duplicate pointer".into());}
    tracker.insert(address,requested_bytes as u64,tx.bytes as u64,ProcessLocalDeviceId(0));installed.tracker_inserted=true;
    commit_credit(address,installed.handles.clone())?;Ok(())
}
fn rollback_metadata(table:&mut nixie_common::shm::AllocationTable,tracker:&crate::memory::AllocTracker,_tx:&Transaction,installed:&Installed) {
    if installed.tracker_inserted {tracker.remove(installed.pointer);}
    if let Some(index)=installed.entry_index {table.entry.remove(index);}
    for index in &installed.indices {table.handle_list.free_handle_by_raw_idx(*index);}
}

pub(super) fn allocate(pointer:*mut *mut libc::c_void,size:usize,device:i32)->cudaError_enum {
    if pointer.is_null() || size==0 || device!=0 || credit::check_allocator().is_err() {return CUDA_ERROR_NOT_SUPPORTED;}
    if let Err(error)=credit::check_primary_context(true) {credit::poison(&error);return CUDA_ERROR_NOT_SUPPORTED;}
    let Some(rounded)=size.checked_add(MIN_ALLOCATION_SIZE-1).map(|n|n&!(MIN_ALLOCATION_SIZE-1)) else{return CUDA_ERROR_OUT_OF_MEMORY;};
    // Stream/context setup may communicate; finish it before acquiring a lease.
    init_memory_for_device(device);
    let _lease=SCHED_CTL.launch_permit(LaunchType::Malloc);
    let mut reservation=match credit::reserve(rounded as u64) {Ok(v)=>v,Err(error)=>{credit::poison(&error);return CUDA_ERROR_OUT_OF_MEMORY;}};
    let mut driver=CudaDriver{device};let mut tx=Transaction::new(rounded);
    if let Err(error)=tx.populate(&mut driver,MAX_ALLOCATION_SIZE) {
        if let Err(cleanup)=tx.rollback(&mut driver) {reservation.abandon();credit::poison(&format!("E5 allocation rollback failed: {cleanup:?}"));}
        return error;
    }
    let address=tx.address.unwrap();
    let mut table=GENERIC_DATA.get_or_init(should_have_initialized).lock(device as usize);
    let mut installed=Installed::default();
    let result=install_metadata(&mut table,&tx,size,global_tracker(),&mut installed,|pointer,handles|reservation.commit(pointer,handles));
    if let Err(error)=result {
        if let Err(cleanup)=tx.rollback(&mut driver) {reservation.abandon();credit::poison(&format!("{error}; physical rollback failed: {cleanup:?}"));return CUDA_ERROR_OUT_OF_MEMORY;}
        rollback_metadata(&mut table,global_tracker(),&tx,&installed);
        drop(table);credit::poison(&error);return CUDA_ERROR_OUT_OF_MEMORY;
    }
    CURRENT_ALLOCATION_SIZE[device as usize].fetch_add(rounded as u64,std::sync::atomic::Ordering::Relaxed);
    for handle in &installed.handles {
        let stored=table.handle_list.get_handle_by_raw_idx(std::num::NonZeroU32::new(handle.idx).unwrap()).unwrap();
        crate::utils::trace_record(serde_json::json!({"event_type":"allocation_map","source":"sidecar","pid":std::process::id(),
            "monotonic_ns":nixie_common::general::monotonic_timestamp_ns(),"base":stored.addr,"bytes":stored.size,
            "allocation_id":format!("{}<{}>",handle.idx,handle.generation),"e5":true}).to_string());
    }
    unsafe{*pointer=address as *mut libc::c_void;}CUDA_SUCCESS
}

pub(super) fn free(pointer:*mut libc::c_void)->cudaError_enum {
    if pointer.is_null() {return CUDA_SUCCESS;}
    if credit::check_allocator().is_err() {return CUDA_ERROR_NOT_SUPPORTED;}
    let mut table=GENERIC_DATA.get_or_init(should_have_initialized).lock(0);
    let Some(index)=table.entry.iter().position(|entry|entry.addr==pointer as u64) else{return CUDA_ERROR_INVALID_VALUE;};
    let entry=*table.entry.at(index).unwrap();let mut cursor=Some(entry.handle_idx.idx);let mut handles=Vec::new();let mut indices=Vec::new();
    let mut driver=CudaDriver{device:0};
    while let Some(idx)=cursor {
        let h=table.handle_list.get_handle_by_raw_idx(idx).unwrap();
        if !h.on_gpu || h.cu_handle.is_none() {credit::poison("E5 free attempted on held/off-GPU allocation");return CUDA_ERROR_NOT_SUPPORTED;}
        handles.push(Handle{idx:idx.get(),generation:h.alloc_generation,bytes:h.size as u64});indices.push(idx);cursor=h.next_handle_idx;
    }
    for idx in &indices {
        let h=table.handle_list.get_handle_by_raw_idx_mut(*idx).unwrap();
        if let Err(error)=driver.unmap(h.addr,h.size).and_then(|_|driver.release(h.cu_handle.unwrap())) {
            credit::poison(&format!("E5 physical free failed: {error:?}"));return error;
        }
        h.cu_handle=None;h.on_gpu=false;
    }
    if let Err(error)=driver.release_va(entry.addr,entry.len) {credit::poison(&format!("E5 VA free failed: {error:?}"));return error;}
    for idx in indices {table.handle_list.free_handle_by_raw_idx(idx);}
    table.entry.remove(index);global_tracker().remove(entry.addr);
    if let Err(error)=credit::release(entry.addr,&handles) {credit::poison(&error);return CUDA_ERROR_NOT_SUPPORTED;}
    CURRENT_ALLOCATION_SIZE[0].fetch_sub(entry.len as u64,std::sync::atomic::Ordering::Relaxed);CUDA_SUCCESS
}

#[cfg(test)]
mod tests {
    use super::*;
    #[derive(Default)]struct Fake {calls:usize,fail_at:usize,va:bool,created:std::collections::BTreeSet<u64>,mapped:std::collections::BTreeSet<u64>,next:u64,fail_cleanup:bool}
    impl Fake {fn step(&mut self)->Result<(),cudaError_enum>{self.calls+=1;if self.calls==self.fail_at {Err(CUDA_ERROR_OUT_OF_MEMORY)}else{Ok(())}}}
    impl Driver for Fake {
        fn reserve(&mut self,_:usize)->Result<u64,cudaError_enum>{self.step()?;self.va=true;Ok(4096)}
        fn create(&mut self,_:usize)->Result<u64,cudaError_enum>{self.step()?;self.next+=1;self.created.insert(self.next);Ok(self.next)}
        fn map(&mut self,a:u64,_:usize,_:u64)->Result<(),cudaError_enum>{self.step()?;assert!(self.mapped.insert(a));Ok(())}
        fn access(&mut self,_:u64,_:usize)->Result<(),cudaError_enum>{self.step()}
        fn unmap(&mut self,a:u64,_:usize)->Result<(),cudaError_enum>{if self.fail_cleanup{return Err(CUDA_ERROR_NOT_SUPPORTED);}assert!(self.mapped.remove(&a));Ok(())}
        fn release(&mut self,h:u64)->Result<(),cudaError_enum>{assert!(self.created.remove(&h));Ok(())}
        fn release_va(&mut self,_:u64,_:usize)->Result<(),cudaError_enum>{assert!(self.va);assert!(self.created.is_empty()&&self.mapped.is_empty());self.va=false;Ok(())}
    }
    #[test]fn allocation_failure_at_every_driver_stage_rolls_back_exactly(){
        for fail_at in 1..=7 {let mut driver=Fake{fail_at,..Default::default()};let mut tx=Transaction::new(32);
            assert!(tx.populate(&mut driver,16).is_err());tx.rollback(&mut driver).unwrap();assert!(!driver.va&&driver.created.is_empty()&&driver.mapped.is_empty());}
    }
    #[test]fn real_metadata_and_credit_rejection_branches_rollback_driver_table_tracker_and_ledger(){
        // AllocationTable contains the real fixed-size handle/entry arrays.
        std::thread::Builder::new().stack_size(32*1024*1024).spawn(|| {
            for stage in ["handle_table","entry_table","storage_tracker","credit_commit"] {
                let mut table=nixie_common::shm::AllocationTable::new();let tracker=crate::memory::AllocTracker::new();
                let mut ledger=nixie_common::cohort::CreditLedger::new(64);
                let reserved=if stage=="credit_commit" {16}else{32};ledger.reserve(reserved).unwrap();
                if stage=="handle_table" {
                    // Leave one real free handle, so the second physical chunk
                    // hits the production allocate_handle(None) branch.
                    for _ in 0..nixie_common::HANDLE_NUM-2 {table.handle_list.allocate_handle(1,1).unwrap();}
                }
                if stage=="entry_table" {for _ in 0..8192 {table.entry.push(AllocationEntry::default()).unwrap();}}
                if stage=="storage_tracker" {tracker.insert(4096,8,8,ProcessLocalDeviceId(0));}
                let baseline_entries=table.entry.len();
                let mut driver=Fake::default();let mut tx=Transaction::new(32);tx.populate(&mut driver,16).unwrap();
                let mut installed=Installed::default();
                let error=install_metadata(&mut table,&tx,32,&tracker,&mut installed,|pointer,handles|ledger.commit(nixie_common::cohort::CreditAllocation{pointer,bytes:32,handles})).unwrap_err();
                assert!(match stage {"handle_table"=>error.contains("handle table"),"entry_table"=>error.contains("table entry"),"storage_tracker"=>error.contains("tracker duplicate"),_=>error.contains("credit commit")},"{stage}: {error}");
                assert!(installed.indices.len()>0);if stage=="credit_commit" {assert!(installed.entry_index.is_some()&&installed.tracker_inserted);}
                tx.rollback(&mut driver).unwrap();rollback_metadata(&mut table,&tracker,&tx,&installed);ledger.rollback(reserved).unwrap();
                assert!(!driver.va&&driver.created.is_empty()&&driver.mapped.is_empty());assert_eq!(table.entry.len(),baseline_entries);
                // Raw-index lookup deliberately exposes free slots too; valid
                // plus cleared extent is the actual freelist release contract.
                assert!(installed.indices.iter().all(|idx|table.handle_list.get_handle_by_raw_idx(*idx)
                    .is_some_and(|h|!h.valid && !h.on_gpu && h.addr==0 && h.size==0)));
                assert_eq!(tracker.find_exact(4096).is_some(),stage=="storage_tracker");
                assert_eq!(ledger.snapshot().logical_committed_bytes,0);assert_eq!(ledger.snapshot().pending_bytes,0);
            }
        }).unwrap().join().unwrap();
    }
    #[test]fn failed_cleanup_remains_uncertain_and_keeps_virtual_reservation(){
        let mut driver=Fake::default();let mut tx=Transaction::new(32);tx.populate(&mut driver,16).unwrap();driver.fail_cleanup=true;
        assert!(tx.rollback(&mut driver).is_err());assert!(driver.va&&!driver.created.is_empty()&&!driver.mapped.is_empty());
    }
}

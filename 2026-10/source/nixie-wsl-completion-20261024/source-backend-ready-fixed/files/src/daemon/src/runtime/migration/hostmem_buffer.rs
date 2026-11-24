use std::collections::HashMap;

use bytes::BytesMut;
use nixie_common::{MAX_ALLOCATION_SIZE, MIN_ALLOCATION_SIZE};

use crate::{
    error::HybridBufferError,
    runtime::migration::{AllocationCapacity, AllocationCount, BufferLocation},
};

use super::BufferId;

pub struct HostMemBufferManager {
    inner: std::sync::Mutex<HostMemBufferInner>,
}

pub(crate) struct BlockMemBuffer(pub BytesMut);

impl BlockMemBuffer {
    pub fn new() -> Self {
        Self(BytesMut::with_capacity(MIN_ALLOCATION_SIZE))
    }
}

impl HostMemBufferManager {
    pub fn new(in_mem_size: usize, extra_burst_size: usize, preallocate: bool) -> Self {
        let max_buffer_count = in_mem_size / MIN_ALLOCATION_SIZE;
        let free_buffers = if preallocate {
            let mut bufs = Vec::with_capacity(max_buffer_count);
            for _ in 0..max_buffer_count {
                let mut buf = BlockMemBuffer::new();
                // write random data to the buffer to actually allocate the memory
                buf.0.resize(MIN_ALLOCATION_SIZE, 1);
                buf.0.clear();
                bufs.push(buf);
            }
            bufs
        } else {
            Vec::new()
        };
        let inner = HostMemBufferInner {
            mem_bookkeeping: HashMap::new(),
            free_mem_buffers: free_buffers,
            max_mem_buffer_count: max_buffer_count,
            extra_burst_mem_buffer_count: extra_burst_size / MIN_ALLOCATION_SIZE,
            bookkeeping_block_count: 0,
            borrowed_count: 0,
            peak_active_blocks: 0,
            peak_retained_blocks: 0,
        };
        let manager = Self { inner: std::sync::Mutex::new(inner) };
        manager.inner.lock().unwrap().observe_peak();
        manager
    }

    fn store_preparation(
        inner: &mut std::sync::MutexGuard<'_, HostMemBufferInner>,
        data_len: usize,
    ) -> Result<Vec<BlockMemBuffer>, HybridBufferError> {
        if data_len > MAX_ALLOCATION_SIZE {
            tracing::warn!(
                "Invalid store request: data length = {}",
                nixie_common::general::pretty_size(data_len as u64)
            );
            return Err(HybridBufferError::InvalidInputBuffer);
        }
        if let Some(block_buffers) = inner.alloc_n_buffers(data_len.div_ceil(MIN_ALLOCATION_SIZE)) {
            Ok(block_buffers)
        } else {
            Err(HybridBufferError::MemoryExhausted)
        }
    }

    pub fn store(&self, buffer_id: &BufferId, data: &[u8]) -> Result<(), HybridBufferError> {
        if data.is_empty() || data.len() != buffer_id.size as usize {
            return Err(HybridBufferError::InvalidInputBuffer);
        }
        let mut inner = self.inner.lock().unwrap();
        let mut block_buffers = Self::store_preparation(&mut inner, data.len())?;
        let mut offset = 0;
        for block_buffer in &mut block_buffers {
            let copy_size = std::cmp::min(MIN_ALLOCATION_SIZE, data.len() - offset);
            block_buffer.0.clear();
            block_buffer
                .0
                .extend_from_slice(&data[offset..offset + copy_size]);
            offset += copy_size;
        }
        inner.insert_buffer(buffer_id.clone(), block_buffers);
        Ok(())
    }

    pub fn store_vectored(
        &self,
        buffer_id: &BufferId,
        data: &[std::io::IoSlice<'_>],
    ) -> Result<(), HybridBufferError> {
        let mut inner = self.inner.lock().unwrap();
        let total_size = data.iter().try_fold(0usize, |total, part| total.checked_add(part.len()))
            .ok_or(HybridBufferError::InvalidInputBuffer)?;
        if total_size == 0 || total_size != buffer_id.size as usize {
            return Err(HybridBufferError::InvalidInputBuffer);
        }
        let mut block_buffers = Self::store_preparation(&mut inner, total_size)?;
        // IoSlice boundaries are not allocation boundaries. Always pack into
        // fixed-size owned blocks, including empty or uneven input slices.
        let (mut source_index, mut source_offset, mut remaining) = (0, 0, total_size);
        for dst in &mut block_buffers {
            dst.0.clear();
            let block_size = remaining.min(MIN_ALLOCATION_SIZE);
            while dst.0.len() < block_size {
                while source_offset == data[source_index].len() {
                    source_index += 1;
                    source_offset = 0;
                }
                let count = (block_size - dst.0.len()).min(data[source_index].len() - source_offset);
                dst.0.extend_from_slice(&data[source_index][source_offset..source_offset + count]);
                source_offset += count;
            }
            remaining -= block_size;
        }
        inner.insert_buffer(buffer_id.clone(), block_buffers);
        Ok(())
    }

    fn load_preparation(
        inner: &mut std::sync::MutexGuard<'_, HostMemBufferInner>,
        buffer_id: &BufferId,
        data_len: usize,
    ) -> Result<Vec<BlockMemBuffer>, HybridBufferError> {
        if buffer_id.size == 0 || buffer_id.size as usize > MAX_ALLOCATION_SIZE || data_len < buffer_id.size as usize {
            tracing::warn!(
                "Invalid load request: buffer size = {}, data length = {}",
                nixie_common::general::pretty_size(buffer_id.size as u64),
                nixie_common::general::pretty_size(data_len as u64)
            );
            return Err(HybridBufferError::InvalidInputBuffer);
        }
        if let Some(stored) = inner.mem_bookkeeping.get(buffer_id) {
            // Validate before removing the only stored copy.
            if stored.iter().any(|block| block.0.len() > MIN_ALLOCATION_SIZE)
                || stored.iter().map(|block| block.0.len()).sum::<usize>() != buffer_id.size as usize {
                return Err(HybridBufferError::InvalidInputBuffer);
            }
        }
        if let Some(block_buffers) = inner.remove_buffer(buffer_id) {
            Ok(block_buffers)
        } else {
            Err(HybridBufferError::NoBufferId(buffer_id.clone()))
        }
    }

    pub fn load_to(
        &self,
        buffer_id: &BufferId,
        data: &mut [u8],
    ) -> Result<BufferLocation, HybridBufferError> {
        let mut inner = self.inner.lock().unwrap();
        let block_buffers = Self::load_preparation(&mut inner, buffer_id, data.len())?;
        let mut offset = 0;
        for block_buffer in &block_buffers {
            let copy_size = block_buffer.0.len();
            data[offset..offset + copy_size].copy_from_slice(&block_buffer.0);
            offset += copy_size;
        }
        Ok(BufferLocation::HostMem)
    }

    pub fn load_to_vectored(
        &self,
        buffer_id: &BufferId,
        data: &mut [std::io::IoSliceMut<'_>],
    ) -> Result<BufferLocation, HybridBufferError> {
        let mut inner = self.inner.lock().unwrap();
        let total_size = data.iter().try_fold(0usize, |total, part| total.checked_add(part.len()))
            .ok_or(HybridBufferError::InvalidInputBuffer)?;
        let block_buffers = Self::load_preparation(&mut inner, buffer_id, total_size)?;
        let (mut destination_index, mut destination_offset) = (0, 0);
        for src in &block_buffers {
            let mut source_offset = 0;
            while source_offset < src.0.len() {
                while destination_offset == data[destination_index].len() {
                    destination_index += 1;
                    destination_offset = 0;
                }
                let count = (src.0.len() - source_offset).min(data[destination_index].len() - destination_offset);
                data[destination_index][destination_offset..destination_offset + count]
                    .copy_from_slice(&src.0[source_offset..source_offset + count]);
                destination_offset += count;
                source_offset += count;
            }
        }
        Ok(BufferLocation::HostMem)
    }

    pub fn pop_buffer(&self, buffer_id: &BufferId) -> Option<Vec<BlockMemBuffer>> {
        let mut inner = self.inner.lock().unwrap();
        let res = inner.remove_buffer(buffer_id)?;
        inner.borrowed_count += res.len();
        inner.observe_peak();
        Some(res)
    }

    pub fn allocate_empty_buffer(&self, bytes: usize) -> Option<Vec<BlockMemBuffer>> {
        let mut inner = self.inner.lock().unwrap();
        if bytes == 0 || bytes > MAX_ALLOCATION_SIZE {
            tracing::warn!(
                "Requested allocation size {} exceeds MAX_ALLOCATION_SIZE {}",
                bytes,
                MAX_ALLOCATION_SIZE
            );
            return None;
        }
        let n = bytes.div_ceil(MIN_ALLOCATION_SIZE);
        let mut res = inner.alloc_n_buffers(n)?;
        let mut accumulated_size = 0;
        for buf in &mut res {
            let to_resize =
                std::cmp::min(MIN_ALLOCATION_SIZE, bytes.saturating_sub(accumulated_size));
            buf.0.clear();
            // Each block has its own initialized logical length. The running
            // total is never a valid length for an individual allocation.
            buf.0.resize(to_resize, 0);
            accumulated_size += to_resize;
        }
        inner.borrowed_count += n;
        inner.observe_peak();
        Some(res)
    }

    pub fn return_associated_buffer(&self, buffer_id: BufferId, buffer: Vec<BlockMemBuffer>) {
        let mut inner = self.inner.lock().unwrap();
        assert!(inner.borrowed_count >= buffer.len());
        assert_eq!(
            buffer.iter().map(|b| b.0.len()).sum::<usize>(),
            buffer_id.size as usize
        );
        inner.borrowed_count -= buffer.len();
        inner.insert_buffer(buffer_id, buffer);
    }

    pub fn put_back_mem(&self, buffer: Vec<BlockMemBuffer>) {
        let inner = &mut *self.inner.lock().unwrap();
        assert!(inner.borrowed_count >= buffer.len());
        inner.borrowed_count -= buffer.len();
        for buf in buffer {
            inner.put_back_mem(buf);
        }
    }

    pub fn batch_release(&self, buffer_ids: &[BufferId]) -> usize {
        let inner = &mut *self.inner.lock().unwrap();
        let mut released_count = 0;
        for buffer_id in buffer_ids {
            if let Some(mems) = inner.remove_buffer(buffer_id) {
                for mem in mems {
                    inner.put_back_mem(mem);
                }
                released_count += 1;
            }
        }
        released_count
    }

    pub fn release_process_residual(&self, pid: i32) {
        let inner = &mut *self.inner.lock().unwrap();
        inner.bookkeeping_block_count = 0;
        for (id, mems) in std::mem::take(&mut inner.mem_bookkeeping) {
            if id.pid == pid {
                for mem in mems {
                    inner.put_back_mem(mem);
                }
            } else {
                inner.insert_buffer(id, mems);
            }
        }
    }

    pub fn contains(&self, buffer_id: &BufferId) -> bool {
        self.inner
            .lock()
            .unwrap()
            .mem_bookkeeping
            .contains_key(buffer_id)
    }

    pub fn get_block_count(&self, buffer_id: &BufferId) -> Option<AllocationCount> {
        let inner = self.inner.lock().unwrap();
        let buffers = inner.mem_bookkeeping.get(buffer_id)?;
        Some(AllocationCount(buffers.len() as u32))
    }

    /// Returns: a list of length of free memory segments in bytes.
    pub fn free_blocks_count(&self) -> AllocationCount {
        let inner = self.inner.lock().unwrap();
        let free_count = (inner.max_mem_buffer_count + inner.extra_burst_mem_buffer_count)
            .saturating_sub(inner.bookkeeping_block_count + inner.borrowed_count);
        AllocationCount(free_count as u32)
    }

    pub fn dump_buffers(&self) -> HashMap<BufferId, AllocationCapacity> {
        self.inner
            .lock()
            .unwrap()
            .mem_bookkeeping
            .iter()
            .map(|(k, v)| {
                (
                    k.clone(),
                    AllocationCapacity((v.len() * MIN_ALLOCATION_SIZE) as u32),
                )
            })
            .collect()
    }

    pub fn capacity(&self) -> usize {
        self.inner.lock().unwrap().max_mem_buffer_count * MIN_ALLOCATION_SIZE
    }

    pub fn burst_capacity(&self) -> usize {
        self.inner.lock().unwrap().extra_burst_mem_buffer_count * MIN_ALLOCATION_SIZE
    }

    pub fn effective_capacity(&self) -> usize {
        let inner = self.inner.lock().unwrap();
        (inner.max_mem_buffer_count + inner.extra_burst_mem_buffer_count) * MIN_ALLOCATION_SIZE
    }
}

struct HostMemBufferInner {
    mem_bookkeeping: std::collections::HashMap<BufferId, Vec<BlockMemBuffer>>,
    free_mem_buffers: Vec<BlockMemBuffer>,
    max_mem_buffer_count: usize,
    extra_burst_mem_buffer_count: usize,

    bookkeeping_block_count: usize,

    borrowed_count: usize,
    peak_active_blocks: usize,
    peak_retained_blocks: usize,
}

impl HostMemBufferInner {
    fn alloc_buffer(&mut self) -> Option<BlockMemBuffer> {
        if let Some(buffer) = self.free_mem_buffers.pop() {
            Some(buffer)
        } else if self.bookkeeping_block_count + self.borrowed_count
            < self.max_mem_buffer_count + self.extra_burst_mem_buffer_count
        {
            let new_buffer = BlockMemBuffer::new();
            Some(new_buffer)
        } else {
            None
        }
    }

    fn alloc_n_buffers(&mut self, n: usize) -> Option<Vec<BlockMemBuffer>> {
        let allowed_extra_buffer_cnt = (self.max_mem_buffer_count
            + self.extra_burst_mem_buffer_count)
            .saturating_sub(self.bookkeeping_block_count + self.borrowed_count);
        // Reusable free blocks are already part of this allowance, not extra
        // credit. Adding them again can exceed the base+burst ownership cap.
        if allowed_extra_buffer_cnt < n {
            return None;
        }
        let mut buffers = Vec::with_capacity(n);
        for _ in 0..n {
            if let Some(buf) = self.free_mem_buffers.pop() {
                buffers.push(buf);
            } else {
                buffers.push(BlockMemBuffer::new());
            }
        }
        // Include temporary owned blocks before store() replaces an old key
        // or transfers them into the borrowed/stored accounting categories.
        self.observe_peak_with_pending(n);
        Some(buffers)
    }

    fn put_back_mem(&mut self, buffer: BlockMemBuffer) {
        if self.free_mem_buffers.len() < self.max_mem_buffer_count {
            self.free_mem_buffers.push(buffer);
        }
        self.observe_peak();
    }

    fn insert_buffer(&mut self, buffer_id: BufferId, buffer: Vec<BlockMemBuffer>) {
        self.bookkeeping_block_count += buffer.len();
        if let Some(previous) = self.mem_bookkeeping.insert(buffer_id, buffer) {
            self.bookkeeping_block_count -= previous.len();
        }
        self.observe_peak();
    }

    fn remove_buffer(&mut self, buffer_id: &BufferId) -> Option<Vec<BlockMemBuffer>> {
        let res = self.mem_bookkeeping.remove(buffer_id)?;
        self.bookkeeping_block_count -= res.len();
        Some(res)
    }

    fn observe_peak(&mut self) {
        self.observe_peak_with_pending(0);
    }

    fn observe_peak_with_pending(&mut self, pending_blocks: usize) {
        let active = self.bookkeeping_block_count + self.borrowed_count + pending_blocks;
        let retained = active + self.free_mem_buffers.len();
        if active <= self.peak_active_blocks && retained <= self.peak_retained_blocks { return; }
        self.peak_active_blocks = self.peak_active_blocks.max(active);
        self.peak_retained_blocks = self.peak_retained_blocks.max(retained);
        if nixie_common::general::event_trace_enabled() {
            tracing::debug!("NIXIE_EVENT {}", serde_json::json!({
                "event_type":"hostmem_peak", "source":"hostmem_buffer_manager",
                "monotonic_ns":nixie_common::general::monotonic_timestamp_ns(),
                "base_capacity_bytes":self.max_mem_buffer_count * MIN_ALLOCATION_SIZE,
                "burst_capacity_bytes":self.extra_burst_mem_buffer_count * MIN_ALLOCATION_SIZE,
                "effective_capacity_bytes":(self.max_mem_buffer_count + self.extra_burst_mem_buffer_count) * MIN_ALLOCATION_SIZE,
                "active_bytes":active * MIN_ALLOCATION_SIZE,
                "pending_bytes":pending_blocks * MIN_ALLOCATION_SIZE,
                "retained_bytes":retained * MIN_ALLOCATION_SIZE,
                "peak_active_bytes":self.peak_active_blocks * MIN_ALLOCATION_SIZE,
                "peak_retained_bytes":self.peak_retained_blocks * MIN_ALLOCATION_SIZE
            }));
        }
    }
}

#[cfg(test)]
mod tests {
    use std::{io::{IoSlice, IoSliceMut}, num::NonZeroU32};

    use nixie_common::{GlobalDeviceId, shm::PhysicalMemoryHandleId};

    use super::*;
    use crate::runtime::migration::StorageBufferManager;

    const BLOCK: usize = MIN_ALLOCATION_SIZE;

    fn id(key: i32, size: usize) -> BufferId {
        BufferId {
            pid: key,
            device_id: GlobalDeviceId(0),
            block_id: PhysicalMemoryHandleId::new(1, NonZeroU32::new(1).unwrap()),
            size: size as u32,
        }
    }

    fn payload(size: usize) -> Vec<u8> {
        (0..size).map(|index| ((index * 17 + index / BLOCK * 31) % 251) as u8).collect()
    }

    fn assert_accounting(manager: &HostMemBufferManager, stored: usize, borrowed: usize) {
        let inner = manager.inner.lock().unwrap();
        assert_eq!(inner.bookkeeping_block_count, stored);
        assert_eq!(inner.mem_bookkeeping.values().map(Vec::len).sum::<usize>(), stored);
        assert_eq!(inner.borrowed_count, borrowed);
        let limit = inner.max_mem_buffer_count + inner.extra_burst_mem_buffer_count;
        assert!(stored + borrowed + inner.free_mem_buffers.len() <= limit);
        assert!(inner.peak_active_blocks <= limit);
        assert!(inner.peak_retained_blocks <= limit);
        for block in inner.mem_bookkeeping.values().flatten().chain(inner.free_mem_buffers.iter()) {
            assert!(block.0.len() <= BLOCK);
            assert!(block.0.len() <= block.0.capacity());
            assert_eq!(block.0.capacity(), BLOCK, "IoSlice shape must never enlarge a physical block");
        }
    }

    #[test]
    fn initialized_empty_buffers_have_per_block_lengths_and_return_all_borrowed_blocks() {
        for size in [1, BLOCK, 2 * BLOCK, 3 * BLOCK, 3 * BLOCK + 73] {
            let manager = HostMemBufferManager::new(4 * BLOCK, 0, false);
            let before = manager.free_blocks_count();
            let buffer = manager.allocate_empty_buffer(size).unwrap();
            assert_eq!(buffer.len(), size.div_ceil(BLOCK));
            assert_eq!(buffer.iter().map(|block| block.0.len()).sum::<usize>(), size);
            for (index, block) in buffer.iter().enumerate() {
                assert_eq!(block.0.len(), (size - index * BLOCK).min(BLOCK));
                assert_eq!(block.0.capacity(), BLOCK);
                assert!(block.0.iter().all(|byte| *byte == 0));
            }
            assert_accounting(&manager, 0, buffer.len());
            manager.put_back_mem(buffer);
            assert_eq!(manager.free_blocks_count(), before);
            assert_accounting(&manager, 0, 0);
        }
    }

    #[test]
    fn preallocated_or_recycled_free_pool_does_not_add_capacity_credit() {
        let manager = HostMemBufferManager::new(2 * BLOCK, 0, true);
        assert!(manager.allocate_empty_buffer(3 * BLOCK).is_none());
        let data = payload(2 * BLOCK);
        let first = id(1, data.len());
        manager.store(&first, &data).unwrap();
        assert_eq!(manager.batch_release(&[first.clone()]), 1);
        manager.store(&first, &data).unwrap();
        assert!(matches!(manager.store(&id(2, 1), &[9]), Err(HybridBufferError::MemoryExhausted)));
        assert!(manager.contains(&first));
        assert_accounting(&manager, 2, 0);
    }

    #[test]
    fn explicit_burst_is_the_only_extra_capacity_and_excess_cache_is_dropped() {
        let manager = HostMemBufferManager::new(BLOCK, 2 * BLOCK, true);
        assert_eq!(manager.capacity(), BLOCK);
        assert_eq!(manager.burst_capacity(), 2 * BLOCK);
        assert_eq!(manager.effective_capacity(), 3 * BLOCK);
        let buffers = manager.allocate_empty_buffer(3 * BLOCK).unwrap();
        assert!(manager.allocate_empty_buffer(1).is_none());
        assert_accounting(&manager, 0, 3);
        manager.put_back_mem(buffers);
        assert_eq!(manager.inner.lock().unwrap().free_mem_buffers.len(), 1);
        assert_eq!(manager.free_blocks_count(), AllocationCount(3));
        assert_accounting(&manager, 0, 0);
    }

    #[test]
    fn vectored_store_and_load_repartition_bytes_across_empty_and_uneven_slices() {
        let data = payload(3 * BLOCK + 71);
        let key = id(1, data.len());
        let manager = HostMemBufferManager::new(4 * BLOCK, 0, false);
        let slices = [
            IoSlice::new(&[]), IoSlice::new(&data[..3]), IoSlice::new(&[]),
            IoSlice::new(&data[3..2 * BLOCK + 31]), IoSlice::new(&data[2 * BLOCK + 31..]),
            IoSlice::new(&[]),
        ];
        manager.store_vectored(&key, &slices).unwrap();
        assert_accounting(&manager, 4, 0);
        let mut output = vec![255; data.len() + 13];
        let (head, rest) = output.split_at_mut(BLOCK - 1);
        let (middle, tail) = rest.split_at_mut(2 * BLOCK + 9);
        let (mut empty_a, mut empty_b, mut empty_c) = ([], [], []);
        manager.load_to_vectored(&key, &mut [
            IoSliceMut::new(&mut empty_a), IoSliceMut::new(head),
            IoSliceMut::new(&mut empty_b), IoSliceMut::new(middle),
            IoSliceMut::new(tail), IoSliceMut::new(&mut empty_c),
        ]).unwrap();
        assert_eq!(&output[..data.len()], data.as_slice());
        assert!(output[data.len()..].iter().all(|byte| *byte == 255));
        assert!(!manager.contains(&key));
        assert_accounting(&manager, 0, 0);
    }

    #[test]
    fn rejected_input_and_short_output_preserve_the_stored_copy() {
        let data = payload(BLOCK + 7);
        let key = id(1, data.len());
        let manager = HostMemBufferManager::new(4 * BLOCK, 0, false);
        manager.store(&key, &data).unwrap();
        assert!(manager.store(&key, &data[..data.len() - 1]).is_err());
        assert!(manager.store_vectored(&key, &[IoSlice::new(&data[..10])]).is_err());
        assert!(manager.store(&id(2, 0), &[]).is_err());
        assert!(manager.allocate_empty_buffer(0).is_none());
        assert!(manager.allocate_empty_buffer(MAX_ALLOCATION_SIZE + 1).is_none());
        let mut short = vec![0; data.len() - 1];
        assert!(manager.load_to(&key, &mut short).is_err());
        assert!(manager.load_to_vectored(&key, &mut [IoSliceMut::new(&mut short)]).is_err());
        assert!(manager.contains(&key));
        assert_accounting(&manager, 2, 0);
        let mut output = vec![0; data.len()];
        manager.load_to(&key, &mut output).unwrap();
        assert_eq!(output, data);
    }

    #[test]
    fn replacement_counts_one_stored_value_and_records_temporary_owned_blocks() {
        let manager = HostMemBufferManager::new(2 * BLOCK, 0, false);
        let key = id(1, 17);
        manager.store(&key, &[1; 17]).unwrap();
        manager.store(&key, &[2; 17]).unwrap();
        assert_accounting(&manager, 1, 0);
        assert_eq!(manager.inner.lock().unwrap().peak_active_blocks, 2);
        let mut output = [0; 17];
        manager.load_to(&key, &mut output).unwrap();
        assert_eq!(output, [2; 17]);
        assert_eq!(manager.free_blocks_count(), AllocationCount(2));
    }

    #[test]
    fn real_storage_hostmem_roundtrip_preserves_full_and_partial_multiblock_payloads() {
        for size in [BLOCK, 2 * BLOCK, 3 * BLOCK, 3 * BLOCK + 73] {
            let directory = tempfile::tempdir().unwrap();
            let storage = StorageBufferManager::new(&directory.path().join("roundtrip.pagebuffer")).unwrap();
            let hostmem = HostMemBufferManager::new(4 * BLOCK, 0, false);
            let key = id(1, size);
            let data = payload(size);
            hostmem.store(&key, &data).unwrap();
            let outgoing = hostmem.pop_buffer(&key).unwrap();
            assert_accounting(&hostmem, 0, size.div_ceil(BLOCK));
            storage.store_vectored(&key, &outgoing.iter().map(|block| IoSlice::new(&block.0)).collect::<Vec<_>>()).unwrap();
            hostmem.put_back_mem(outgoing);
            assert_accounting(&hostmem, 0, 0);
            assert!(storage.contains(&key));

            let mut incoming = hostmem.allocate_empty_buffer(size).unwrap();
            storage.load_to_vectored(&key, &mut incoming.iter_mut().map(|block| IoSliceMut::new(&mut block.0)).collect::<Vec<_>>()).unwrap();
            hostmem.return_associated_buffer(key.clone(), incoming);
            assert_accounting(&hostmem, size.div_ceil(BLOCK), 0);
            assert!(!storage.contains(&key));
            let mut output = vec![0; size];
            hostmem.load_to(&key, &mut output).unwrap();
            assert_eq!(output, data, "size = {size}");
            assert_accounting(&hostmem, 0, 0);
            assert_eq!(hostmem.free_blocks_count(), AllocationCount(4));
        }
    }

    #[test]
    fn process_cleanup_preserves_other_process_ownership_and_borrowed_blocks() {
        let manager = HostMemBufferManager::new(4 * BLOCK, 0, false);
        let a = id(1, BLOCK + 7);
        let b = id(2, 31);
        manager.store(&a, &payload(a.size as usize)).unwrap();
        manager.store(&b, &[8; 31]).unwrap();
        let borrowed = manager.allocate_empty_buffer(17).unwrap();
        manager.release_process_residual(a.pid);
        assert!(!manager.contains(&a));
        assert!(manager.contains(&b));
        assert_accounting(&manager, 1, 1);
        manager.put_back_mem(borrowed);
        manager.batch_release(&[b]);
        assert_accounting(&manager, 0, 0);
        assert_eq!(manager.free_blocks_count(), AllocationCount(4));
    }
}

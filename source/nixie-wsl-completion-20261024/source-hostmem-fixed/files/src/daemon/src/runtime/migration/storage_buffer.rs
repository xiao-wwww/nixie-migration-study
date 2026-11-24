use std::{
    collections::HashMap,
    io::{IoSlice, IoSliceMut, Read, Seek, Write},
    path::Path,
};

use nixie_common::MAX_ALLOCATION_SIZE;

use crate::{
    error::HybridBufferError,
    runtime::migration::{AllocationCapacity, AllocationInfo, BufferId},
};

pub struct StorageBufferManager {
    inner: std::sync::Mutex<StorageBufferInner>,
}

impl StorageBufferManager {
    pub fn new(disk_path: &Path) -> Result<Self, HybridBufferError> {
        let file = std::fs::OpenOptions::new()
            .read(true)
            .write(true)
            .create(true)
            .truncate(true)
            .open(disk_path)
            .map_err(|e| HybridBufferError::IoError(e, "Failed to open disk file".to_string()))?;
        let inner = StorageBufferInner {
            file,
            disk_bookkeeping: HashMap::new(),
            free_disk_buffers: Vec::new(),
            file_size: 0,
        };
        Ok(Self {
            inner: std::sync::Mutex::new(inner),
        })
    }

    pub fn store_vectored(
        &self,
        buffer_id: &BufferId,
        data: &[IoSlice<'_>],
    ) -> Result<(), HybridBufferError> {
        let mut inner = self.inner.lock().unwrap();
        if data.iter().map(|b| b.len()).sum::<usize>() > MAX_ALLOCATION_SIZE {
            return Err(HybridBufferError::InvalidInputBuffer);
        }

        let alloc_info = inner.save_to_disk_vectored(data)?;
        inner.disk_bookkeeping.insert(buffer_id.clone(), alloc_info);
        Ok(())
    }

    pub fn load_to_vectored(
        &self,
        buffer_id: &BufferId,
        data: &mut [IoSliceMut<'_>],
    ) -> Result<(), HybridBufferError> {
        let mut inner = self.inner.lock().unwrap();
        let total_dst_buf_size: usize = data.iter().map(|b| b.len()).sum();
        if buffer_id.size > (MAX_ALLOCATION_SIZE as u32)
            || (total_dst_buf_size < buffer_id.size as usize)
        {
            tracing::error!(
                "Invalid input buffer for load_to_vectored: buffer_id size {}, data len {}",
                buffer_id.size,
                total_dst_buf_size
            );
            return Err(HybridBufferError::InvalidInputBuffer);
        }
        if let Some(info) = inner.disk_bookkeeping.get(buffer_id).cloned() {
            // Failed/short IO must not remove the only discoverable source.
            // This lock keeps the source extent owned until the full read has
            // succeeded; only then can another store reuse it.
            inner.load_from_disk_vectored(info.addr, buffer_id.size, data)?;
            inner.disk_bookkeeping.remove(buffer_id);
            inner.put_back_disk(info);
            Ok(())
        } else {
            Err(HybridBufferError::NoBufferId(buffer_id.clone()))
        }
    }

    pub fn batch_release(&self, buffer_ids: &[BufferId]) -> usize {
        let inner = &mut *self.inner.lock().unwrap();
        let mut released_count = 0;
        for buffer_id in buffer_ids {
            if let Some(info) = inner.disk_bookkeeping.remove(buffer_id) {
                inner.put_back_disk(info);
                released_count += 1;
            }
        }
        released_count
    }

    pub fn release_process_residual(&self, pid: i32) {
        let inner = &mut *self.inner.lock().unwrap();
        for (id, alloc_info) in std::mem::take(&mut inner.disk_bookkeeping) {
            if id.pid == pid {
                inner.free_disk_buffers.push(alloc_info);
            } else {
                inner.disk_bookkeeping.insert(id, alloc_info);
            }
        }
    }

    pub fn contains(&self, buffer_id: &BufferId) -> bool {
        self.inner
            .lock()
            .unwrap()
            .disk_bookkeeping
            .contains_key(buffer_id)
    }

    pub fn dump_buffers(&self) -> HashMap<BufferId, AllocationCapacity> {
        self.inner
            .lock()
            .unwrap()
            .disk_bookkeeping
            .iter()
            .map(|(k, v)| (k.clone(), AllocationCapacity(v.block_size as u32)))
            .collect()
    }
}

struct StorageBufferInner {
    file: std::fs::File,
    disk_bookkeeping: std::collections::HashMap<BufferId, AllocationInfo>,
    free_disk_buffers: Vec<AllocationInfo>,
    file_size: u64,
}

impl StorageBufferInner {
    fn put_back_disk(&mut self, alloc_info: AllocationInfo) {
        assert_eq!(alloc_info.block_size, MAX_ALLOCATION_SIZE as u64);
        self.free_disk_buffers.push(alloc_info);
    }

    fn save_to_disk_vectored(
        &mut self,
        bufs: &[IoSlice<'_>],
    ) -> Result<AllocationInfo, HybridBufferError> {
        let expected_size: usize = bufs.iter().map(|b| b.len()).sum();
        let alloc_info = if let Some(alloc_info) = self.free_disk_buffers.pop() {
            assert_eq!(alloc_info.block_size, MAX_ALLOCATION_SIZE as u64);
            alloc_info
        } else {
            let offset = self.file_size;
            let new_size = self.file_size.checked_add(MAX_ALLOCATION_SIZE as u64).ok_or_else(|| {
                HybridBufferError::IoError(
                    std::io::Error::new(std::io::ErrorKind::InvalidInput, "Disk buffer size overflow"),
                    "Failed to extend disk buffer".to_string(),
                )
            })?;
            self.file.set_len(new_size).map_err(|e| {
                HybridBufferError::IoError(e, "Failed to set file length".to_string())
            })?;
            self.file_size = new_size;
            AllocationInfo { addr: offset, block_size: MAX_ALLOCATION_SIZE as u64 }
        };
        let write_result = (|| {
            self.file
                .seek(std::io::SeekFrom::Start(alloc_info.addr))
                .map_err(|e| HybridBufferError::IoError(e, "Failed to seek in file".to_string()))?;
            let write_len = self
                .file
                .write_vectored(bufs)
                .map_err(|e| HybridBufferError::IoError(e, "Failed to write to file".to_string()))?;
            if write_len != expected_size {
                return Err(HybridBufferError::IoError(
                    std::io::Error::new(
                        std::io::ErrorKind::WouldBlock,
                        "Failed to write enough data to file",
                    ),
                    "Failed to write enough data to file".to_string(),
                ));
            }
            Ok(())
        })();
        if let Err(error) = write_result {
            // The extent has never been published in disk_bookkeeping. Partial
            // bytes in it are not valid source data and may safely be replaced.
            self.put_back_disk(alloc_info);
            return Err(error);
        }
        Ok(alloc_info)
    }

    fn load_from_disk_vectored(
        &mut self,
        offset: u64,
        read_length: u32,
        data: &mut [IoSliceMut<'_>],
    ) -> Result<(), HybridBufferError> {
        self.file
            .seek(std::io::SeekFrom::Start(offset))
            .map_err(|e| HybridBufferError::IoError(e, "Failed to seek in file".to_string()))?;
        assert_eq!(
            data.iter().map(|d| d.len()).sum::<usize>(),
            read_length as usize
        );
        let read_len = self.file.read_vectored(data).map_err(|e| {
            HybridBufferError::IoError(e, "Failed to read vectored from file".to_string())
        })?;
        if read_len != read_length as usize {
            return Err(HybridBufferError::IoError(
                std::io::Error::new(
                    std::io::ErrorKind::WouldBlock,
                    "Failed to read enough data from file",
                ),
                "Failed to read enough data from file".to_string(),
            ));
        }
        Ok(())
    }
}

#[cfg(test)]
mod tests {
    use std::num::NonZeroU32;

    use nixie_common::{GlobalDeviceId, shm::PhysicalMemoryHandleId};

    use super::*;

    fn id(pid: i32, size: usize) -> BufferId {
        BufferId {
            pid,
            device_id: GlobalDeviceId(0),
            block_id: PhysicalMemoryHandleId::new(1, NonZeroU32::new(1).unwrap()),
            size: size as u32,
        }
    }

    #[test]
    fn truncated_read_fails_and_keeps_source_owned_until_a_complete_retry() {
        for truncated_size in [0, 37] {
            let directory = tempfile::tempdir().unwrap();
            let path = directory.path().join("read-failure.pagebuffer");
            let manager = StorageBufferManager::new(&path).unwrap();
            let payload: Vec<u8> = (0..4096).map(|i| (i % 251) as u8).collect();
            let key = id(1, payload.len());
            manager.store_vectored(&key, &[IoSlice::new(&payload)]).unwrap();
            let source_address = manager.inner.lock().unwrap().disk_bookkeeping[&key].addr;
            let mut external_file = std::fs::OpenOptions::new().write(true).open(&path).unwrap();
            external_file.set_len(truncated_size).unwrap();

            let mut output = vec![255; payload.len()];
            assert!(matches!(manager.load_to_vectored(&key, &mut [IoSliceMut::new(&mut output)]), Err(HybridBufferError::IoError(_, _))));
            assert!(manager.contains(&key));
            assert!(manager.dump_buffers().contains_key(&key));
            {
                let inner = manager.inner.lock().unwrap();
                assert_eq!(inner.disk_bookkeeping[&key].addr, source_address);
                assert!(inner.free_disk_buffers.is_empty(), "failed source must not be reusable");
            }
            // Metadata retention is not a claim that truncated bytes survived.
            // Restore the fixture explicitly, then verify a full successful read
            // commits consumption and returns the extent exactly once.
            external_file.seek(std::io::SeekFrom::Start(source_address)).unwrap();
            external_file.write_all(&payload).unwrap();
            manager.load_to_vectored(&key, &mut [IoSliceMut::new(&mut output)]).unwrap();
            assert_eq!(output, payload);
            assert!(!manager.contains(&key));
            let inner = manager.inner.lock().unwrap();
            assert_eq!(inner.free_disk_buffers.len(), 1);
            assert_eq!(inner.free_disk_buffers[0].addr, source_address);
        }
    }

    #[test]
    fn failed_write_returns_unpublished_extent_without_overwriting_other_metadata() {
        let directory = tempfile::tempdir().unwrap();
        let path = directory.path().join("write-failure.pagebuffer");
        let manager = StorageBufferManager::new(&path).unwrap();
        let live = id(1, 64);
        let recycled = id(2, 64);
        manager.store_vectored(&live, &[IoSlice::new(&[7; 64])]).unwrap();
        manager.store_vectored(&recycled, &[IoSlice::new(&[8; 64])]).unwrap();
        manager.batch_release(&[recycled.clone()]);
        let reusable_address;
        {
            let mut inner = manager.inner.lock().unwrap();
            reusable_address = inner.free_disk_buffers[0].addr;
            inner.file = std::fs::OpenOptions::new().read(true).open(&path).unwrap();
        }
        assert!(matches!(manager.store_vectored(&recycled, &[IoSlice::new(&[9; 64])]), Err(HybridBufferError::IoError(_, _))));
        assert!(!manager.contains(&recycled));
        assert!(manager.contains(&live));
        {
            let mut inner = manager.inner.lock().unwrap();
            assert_eq!(inner.free_disk_buffers.len(), 1);
            assert_eq!(inner.free_disk_buffers[0].addr, reusable_address);
            inner.file = std::fs::OpenOptions::new().read(true).write(true).open(&path).unwrap();
        }
        manager.store_vectored(&recycled, &[IoSlice::new(&[9; 64])]).unwrap();
        assert_eq!(manager.inner.lock().unwrap().disk_bookkeeping[&recycled].addr, reusable_address);
        let mut output = [0; 64];
        manager.load_to_vectored(&live, &mut [IoSliceMut::new(&mut output)]).unwrap();
        assert_eq!(output, [7; 64]);
    }

    #[test]
    fn failed_file_growth_does_not_advance_the_extent_allocator() {
        let directory = tempfile::tempdir().unwrap();
        let path = directory.path().join("growth-failure.pagebuffer");
        let manager = StorageBufferManager::new(&path).unwrap();
        manager.inner.lock().unwrap().file = std::fs::OpenOptions::new().read(true).open(&path).unwrap();
        let key = id(1, 1);
        assert!(manager.store_vectored(&key, &[IoSlice::new(&[1])]).is_err());
        assert!(!manager.contains(&key));
        let inner = manager.inner.lock().unwrap();
        assert_eq!(inner.file_size, 0);
        assert!(inner.free_disk_buffers.is_empty());
        assert_eq!(std::fs::metadata(path).unwrap().len(), 0);
    }
}

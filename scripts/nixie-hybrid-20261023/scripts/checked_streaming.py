from pathlib import Path
p=Path('/home/biubiu/Nixie/src/sidecar/src/memory/streaming.rs')
t=p.read_text()
assert 'static MIGRATION_FAILED' not in t
t=t.replace('default_alloc_prop, map_mem_handle, unmap_and_release_mem_handle','default_alloc_prop, unmap_and_release_mem_handle')
marker='fn mark_context_ended(device: i32) {'
assert t.count(marker)==1
t=t.replace(marker,Path(__file__).with_name('streaming_checked_helpers.rs.txt').read_text()+'\n'+marker)
t=t.replace('    is_valid: bool,','    restore: Option<RestoreAllocation>,')
start=t.index('    pub fn migrate(&mut self, args:')
end=t.index('\n}\n\nfn get_host_buffer_ptr',start)
t=t[:start]+Path(__file__).with_name('streaming_checked_methods.rs.txt').read_text()+t[end:]
old='''            warn_eprintln!("Invalid device ID: {}", device_id);
        }
        migrators[device_id as usize]
            .as_mut()
            .expect("Migration streams must be initialized before allocating memory")
            .migrate(task);'''
new='''            warn_eprintln!("Invalid device ID: {}", device_id);
            return;
        }
        let Some(migrator) = migrators.get_mut(device_id as usize).and_then(Option::as_mut) else {
            warn_eprintln!("Migration streams are not initialized for device {}", device_id);
            return;
        };
        migrator.migrate(task);'''
assert t.count(old)==1
t=t.replace(old,new)
t+='''

#[cfg(test)]
mod checked_migration_tests {
    use super::*;
    #[test]
    fn cuda_failures_are_not_successful_copy_completions() {
        assert!(checked_cuda(cudaError_enum::CUDA_SUCCESS, "test").is_ok());
        assert_eq!(checked_cuda(cudaError_enum::CUDA_ERROR_OUT_OF_MEMORY, "test"), Err(cudaError_enum::CUDA_ERROR_OUT_OF_MEMORY));
        assert_eq!(checked_cuda(cudaError_enum::CUDA_ERROR_DEINITIALIZED, "test"), Err(cudaError_enum::CUDA_ERROR_DEINITIALIZED));
        assert!(checked_cuda(cudaError_enum::CUDA_ERROR_INVALID_VALUE, "test").is_err());
    }
}
'''
p.write_text(t)
print('CHECKED_MIGRATION_STREAMING_APPLIED')

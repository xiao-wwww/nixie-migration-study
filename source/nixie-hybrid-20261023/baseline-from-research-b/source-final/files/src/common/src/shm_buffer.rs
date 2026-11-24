use nix::libc;
use std::ffi::CString;

pub struct ShmBuffer {
    // control data
    shm_path: CString,
    shm_fd: i32,
    is_creator: bool,
    // buffer
    shm_addr: u64,
    shm_size: usize,
}

impl ShmBuffer {
    pub fn new(shm_path: &str, shm_size: usize, is_creator: bool) -> Result<Self, std::io::Error> {
        let oflag = if is_creator {
            libc::O_RDWR | libc::O_CREAT
        } else {
            libc::O_RDWR
        };
        let cstr_shm_path = CString::new(shm_path).map_err(|err| {
            std::io::Error::new(std::io::ErrorKind::InvalidInput, err)
        })?;
        let shm_fd =
            unsafe { libc::shm_open(cstr_shm_path.as_ptr(), oflag, libc::S_IRUSR | libc::S_IWUSR) };
        if shm_fd < 0 {
            return Err(std::io::Error::last_os_error());
        }

        if unsafe { libc::ftruncate(shm_fd, shm_size as libc::off_t) } < 0 {
            let error = std::io::Error::last_os_error();
            unsafe { libc::close(shm_fd) };
            if is_creator {
                unsafe { libc::shm_unlink(cstr_shm_path.as_ptr()) };
            }
            return Err(error);
        }

        let shm_addr = unsafe {
            libc::mmap(
                std::ptr::null_mut(),
                shm_size,
                libc::PROT_READ | libc::PROT_WRITE,
                libc::MAP_SHARED,
                shm_fd,
                0,
            )
        };
        if shm_addr == libc::MAP_FAILED {
            let error = std::io::Error::last_os_error();
            unsafe { libc::close(shm_fd) };
            if is_creator {
                unsafe { libc::shm_unlink(cstr_shm_path.as_ptr()) };
            }
            return Err(error);
        }

        Ok(Self {
            shm_path: cstr_shm_path,
            shm_fd,
            shm_size,
            shm_addr: shm_addr as u64,
            is_creator,
        })
    }

    /// # Safety
    /// The caller must ensure the shm buffer is valid
    pub unsafe fn at_offset(&self, offset: u64, size: usize) -> Option<*mut u8> {
        if offset + size as u64 > self.shm_size as u64 {
            return None;
        }
        Some((self.shm_addr + offset) as *mut u8)
    }

    pub fn size(&self) -> usize {
        self.shm_size
    }
}

impl Drop for ShmBuffer {
    fn drop(&mut self) {
        unsafe {
            libc::munmap(self.shm_addr as *mut libc::c_void, self.shm_size);
            libc::close(self.shm_fd);
            if self.is_creator {
                libc::shm_unlink(self.shm_path.as_ptr());
            }
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::sync::atomic::{AtomicU64, Ordering};

    fn unique_name() -> String {
        static NEXT_ID: AtomicU64 = AtomicU64::new(0);
        format!(
            "/nixie-shm-test-{}-{}-{}",
            std::process::id(),
            std::time::SystemTime::now()
                .duration_since(std::time::UNIX_EPOCH)
                .unwrap()
                .as_nanos(),
            NEXT_ID.fetch_add(1, Ordering::Relaxed)
        )
    }

    fn assert_name_missing(name: &str) {
        let name = CString::new(name).unwrap();
        let fd = unsafe { libc::shm_open(name.as_ptr(), libc::O_RDWR, 0) };
        if fd >= 0 {
            unsafe { libc::close(fd) };
            panic!("shared memory name still exists");
        }
        assert_eq!(
            std::io::Error::last_os_error().raw_os_error(),
            Some(libc::ENOENT)
        );
    }

    #[test]
    fn only_creator_unlinks_and_existing_mapping_remains_valid() {
        let name = unique_name();
        let creator = ShmBuffer::new(&name, 4096, true).unwrap();
        let attached = ShmBuffer::new(&name, 4096, false).unwrap();
        unsafe {
            creator.at_offset(0, 1).unwrap().write(0x5a);
            assert_eq!(attached.at_offset(0, 1).unwrap().read(), 0x5a);
        }

        // A client exit must not remove the name needed by later clients.
        drop(attached);
        let attached = ShmBuffer::new(&name, 4096, false).unwrap();
        drop(creator);
        assert_name_missing(&name);
        // POSIX unlink removes the name, while existing mappings survive.
        unsafe {
            assert_eq!(attached.at_offset(0, 1).unwrap().read(), 0x5a);
        }
        drop(attached);
    }

    #[test]
    fn attaching_missing_name_returns_enoent() {
        let name = unique_name();
        let error = ShmBuffer::new(&name, 4096, false).err().unwrap();
        assert_eq!(error.raw_os_error(), Some(libc::ENOENT));
        assert_name_missing(&name);
    }

    #[test]
    fn failed_mapping_preserves_errno_and_removes_creator_name() {
        let name = unique_name();
        let error = ShmBuffer::new(&name, 0, true).err().unwrap();
        assert_eq!(error.raw_os_error(), Some(libc::EINVAL));
        assert_name_missing(&name);
    }
    #[test]
    fn interior_nul_returns_invalid_input() {
        let name = format!("{}\0trailing", unique_name());
        let error = ShmBuffer::new(&name, 4096, true).err().unwrap();
        assert_eq!(error.kind(), std::io::ErrorKind::InvalidInput);
    }
}
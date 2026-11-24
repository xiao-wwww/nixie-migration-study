# SHM lifetime and open ABI audit — 2026-10-23

## Measured changes and checks

Repository: `/home/biubiu/Nixie` (WSL `Ubuntu-22.04`, user `biubiu`). No AGENTS.md found below `/home/biubiu` during the read-only scan. Windows mirror AGENTS.md was read; no file under `sources/` was modified.

`src/common/src/shm_buffer.rs` had a genuine FFI defect: `Drop` supplied `String::as_ptr()` to `libc::shm_unlink`. Rust String storage does not guarantee a terminating NUL. `new()` already used a valid temporary CString for `shm_open`, but discarded it on successful construction. This patch retains that CString in the object and passes its pointer directly during Drop. Interior-NUL input now returns `InvalidInput` through the existing Result instead of panicking at unwrap. Both ftruncate and mmap failure paths now capture the original OS error before close/unlink can overwrite errno. No other production-source file was changed by this audit.

The intended lifecycle is unchanged: `ShmBufferManager::new` in daemon migration code uses `is_creator=true`; sidecar `init_shm_buffer` uses false. Drop always munmaps/closes its own mapping/descriptor, and only a creator unlinks the name. The retained CString remains alive throughout Drop. Existing mappings remain valid after unlink until their own munmap, as POSIX SHM semantics require.

Four dedicated tests use names containing `nixie-shm-test`, process ID, nanosecond time and a sequence number. They never use the live daemon's `/nixie_shm_buffer` name:

1. A client can exit without removing the name; a later client can attach; creator drop removes the name; an already attached client can still read the shared data.
2. Attaching to an absent unique name returns ENOENT.
3. Interior-NUL input returns InvalidInput.
4. Zero-size mapping fails with EINVAL and removes the creator name.

Command (MEASURED exit 0, 4 passed, 0 failed):

```sh
cd ~/Nixie
CUDARC_CUDA_VERSION=12080 RUSTFLAGS='-L native=/usr/lib/wsl/lib' LD_LIBRARY_PATH=/usr/lib/wsl/lib cargo test --locked -j 2 -p nixie_common --lib shm_buffer::tests -- --nocapture
```

Raw log: `reports/shm-buffer-unit-tests.log` and `~/nixie-experiments/audits/shm-buffer-unit-tests.log`. The initial debug dependency compile took 15.18 seconds. After adding preserved-errno failure-path coverage, the final targeted rebuild took 2.19 seconds, with all four tests completing in 0.00 seconds as reported by Cargo. The final source state was tested. `rustfmt` was unavailable in the installed stable toolchain; no component or package was installed.

## Existing open patch

The previously present `src/sidecar/src/intercept.rs` patch was inspected and preserved. It exports a C variadic function and obtains mode_t only when `O_CREAT` is set or all `O_TMPFILE` bits are set, forwards exactly two or three arguments to RTLD_NEXT open, then calls the existing Nixie entry initialization. This is consistent with the observed Linux open ABI. This audit did not change its implementation.

Artifact `tests/open_abi_regression.c` was compiled with `cc -std=c11 -O0 -Wall -Wextra -Werror -U_FORTIFY_SOURCE ... -ldl`. It invokes open with two arguments for O_RDONLY, O_DIRECTORY, reopening a created file, and a nonexistent path; with three arguments for O_CREAT (checks exact 0640 permissions); and with three arguments for O_TMPFILE when supported (checks exact 0604). It validates descriptor read/write behavior, preserves and checks ENOENT, removes only its own mkdtemp directory, and prints the library supplying open.

Native execution: MEASURED PASS, nine checks, exit 0, O_TMPFILE supported, `open_provider=/lib/x86_64-linux-gnu/libc.so.6`. Raw log `tests/open_abi_native.log`.

The initial compile wrapper failed because its shell-variable path expanded to `/open_abi_regression.c`; no compilation or test execution occurred in that invocation. It was immediately corrected to use absolute paths. The successful command and full native output are retained with the test.

Intercepted execution is delegated to the main experiment coordinator so it can be aligned with the release binary and live-daemon workload sequence. Native PASS alone does not validate interception. A valid intercepted run must show `libnixiesidecar.so` as open_provider and exit 0; its separate raw log should be retained.

## Limits and remaining lifetime concerns

This patch repairs a source-level defect. It does not prove that the unterminated String caused the prior deleted SHM observation; that historical causal claim is UNVERIFIED. Creator exit normally unlinks its own name, and an old creator dropping while another instance uses the same fixed name remains a possible lifecycle failure when single-daemon discipline is violated.

`O_CREAT` does not use `O_EXCL`, so the type does not enforce unique ownership by itself. Single-daemon discipline remains necessary. `new()` currently calls ftruncate even for attaching clients; callers currently use the daemon-supplied size, but size-mismatched clients could resize the object. Client-side ftruncate behavior was not changed in this minimal ABI repair. Failure-path errno preservation was fixed and tested as described above. `at_offset` also performs unchecked unsigned addition; its potential overflow merits a separate bounds-hardening change if that API receives untrusted sizes.

No daemon was started/stopped, no live SHM name was removed, no GPU workload was executed, no package was installed, and no release build was run by this audit. Migration correctness and performance are outside these CPU-only checks.

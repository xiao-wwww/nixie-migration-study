# open ABI regression

No GPU calls are made. The test covers two-argument open(), three-argument O_CREAT with an exact mode, O_TMPFILE when supported, read/write behavior and ENOENT. It creates and removes only its own mkdtemp directory. It prints the shared object providing open so a Nixie run can be distinguished from the native baseline.

WSL compile (replace `<test-dir>` with this directory's /mnt/c path):

```sh
cc -std=c11 -O0 -Wall -Wextra -Werror -U_FORTIFY_SOURCE <test-dir>/open_abi_regression.c -ldl -o <test-dir>/open_abi_regression
<test-dir>/open_abi_regression
LD_LIBRARY_PATH=/usr/lib/wsl/lib ~/Nixie/target/release/nixie run <test-dir>/open_abi_regression
```

Run the Nixie variant with the same live daemon and library used for the workload validation; no daemon restart is required. Test output must show libnixiesidecar.so as open_provider for intercepted evidence.

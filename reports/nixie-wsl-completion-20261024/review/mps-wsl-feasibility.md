# WSL 上 MPS：文档核对、用户态准备与最小验证

2026-10-24；本文件准备时未启动 MPS。实际结果以 `mps-runs/*/result.json` 为准。

## 不把“缺工具”当成结论

原有 PATH、常见 Linux/Windows 路径没有 MPS 可执行文件。官方 WSL-Ubuntu 包索引也未列独立 MPS/compute 包；这证明该发布渠道未提供这些工具，不足以证明所有 WSL 版本在硬件层绝不支持 MPS。

正式 [MPS 文档](https://docs.nvidia.com/deploy/mps/latest/when-to-use-mps.html) 列 Linux 和 QNX，并把 `EXCLUSIVE_PROCESS` 描述为推荐配置。正式 [CUDA on WSL 文档](https://docs.nvidia.com/cuda/wsl-user-guide/index.html) 说明 compute mode 等可修改设备状态在 WSL 有限制，但没有在支持表中直接给出本机 MPS 组合的保证。

检索发现一篇 NVIDIA 论坛回复以“EXCLUSIVE_PROCESS 是必需条件”推导 WSL 不支持 MPS。该前提与上述正式 MPS 文档中的“推荐”不一致，因此**本实验不采用这个推导作为架构结论**。不尝试修改 compute mode 来规避。

## 已取得的用户态文件

从 [NVIDIA Ubuntu22.04 官方包仓库](https://developer.download.nvidia.com/compute/cuda/repos/ubuntu2204/x86_64/) 下载 `libnvidia-compute_610.57.04-1ubuntu1_amd64.deb`：83,894,738 bytes，SHA256 `b164824636b5394bdd7962634defa20c645878aa68a12a7e2fec56d8555c2ba2` 与 HTTPS 包索引完全一致。索引原件及其哈希也保存。没有把它提交给包安装器。

只流式提取以下三个普通文件至本轮自有目录：

| 文件 | 字节数 | SHA256 |
|---|---:|---|
| nvidia-cuda-mps-control | 83,232 | `0c664e37adbf728b2715bb4adfef821e6b6e7af518ca42291cf7ff2844536b84` |
| nvidia-cuda-mps-server | 18,640 | `46ea1200ab043c509a52e9ba11fed3795ab162ba0e034d218c12d0c2f48b8ba6` |
| nvidia-cuda-mps-control.1.gz | 3,437 | `fa8a12bffa5e2cb7e672c1fcc381f0a3cc334e86f4730366d9fd1f153680536c` |

完整包清单、提取收据和 ELF 动态依赖保存在 canonical `tools/mps/`。没有提取 Linux `libcuda`、NVML、GPU compiler 等驱动库；没有执行安装脚本、改动系统路径、安装依赖或加载内核模块。两个可执行文件只静态依赖系统 libc/libpthread/librt/libdl；字符串和 ELF 结果显示运行时通过 `libcuda.so.1` 取得驱动 export table。

固定子进程 `LD_LIBRARY_PATH=/usr/lib/wsl/lib`，保留 Windows 提供的 WSL CUDA 驱动。下载的 Linux 用户态版本 610.57.04 与 Windows 驱动 610.74 属于同一大分支但不是精确同一构建，必须保留这个限制。若导出表/API 初始化失败，单次结果不能区分 WSL 不支持和该用户态/驱动 ABI 不匹配。

## 供主协调者执行的隔离验证

入口：`scripts/mps_minimal_probe.py --run-dir /home/biubiu/nixie-experiments/wsl-completion-20261024/mps-runs/<unique-run-id>`。

脚本读取同包 manpage 中确实存在的参数，先保存 `--help` / `--version`，随后以当前 biubiu 用户在前台 `-f` 启动 control。只对子进程增加含两个 MPS binary 的 PATH，创建该 run 专属的 `pipe/`、`mps-logs/`，不用默认 `/tmp/nvidia-mps` 或 `/var/log/nvidia-mps`。正式说明也要求 server 与 client 使用相同 pipe 目录。[MPS administration](https://docs.nvidia.com/deploy/mps/latest/appendix-common-tasks.html)

启动前若发现任何现有 MPS control/server，立即停止这个验证而不碰它。启动后只请求自己的 UID；保存 server list、status、client list 与日志。只有一个 ACTIVE server 明确列出两个实际 client PID、两项小型 GPU 样本都验证成功，才输出 `MPS_ACTIVE_CLIENT_MAPPING_AND_CORRECTNESS_PASS`。

`CUDA` 可能在 MPS 连接失败时回落为普通运行；因此“有 control socket”“有 server PID”“CUDA 计算成功”均不单独算 MPS 生效。没有 server 时记录 `FAILED_TO_ESTABLISH_MPS_SERVER`；两个客户端未被列出时保留未证实状态。每个客户端仅分配约 0.5 MiB、运行两项 10 ms 探针，不做显存压力。

最后正常退出客户端，向本轮 pipe 发送 quit，并检查自有进程退出。超时只清理本轮创建并记录的进程组。此验证不能证实 Nixie+MPS VMM、迁移或同步范围兼容；只有 Native MPS 生效后才值得继续组合测试。

`LD_DEBUG=libs` 的 loader 日志随原始 stdout/stderr 保存，用于核对实际加载的是 WSL `libcuda.so.1`。不得为了让失败样例运行而把下载包里的 Linux CUDA 驱动库放入搜索路径。

## 实际最小探测结果

主协调者已执行 `mps-runs/20261024-0300-isolated`。help/version 均退出0；前台 control PID669707 退出33，未创建 control socket，未启动客户端，`remaining_mps_processes=[]`，`all_owned_mps_stopped=true`。结果为 `FAILED_TO_START_CONTROL`，不能把后续普通 CUDA 运行计为 MPS 生效。

loader 证据表明确实读取 `/usr/lib/wsl/lib/libcuda.so.1`、`libdxcore.so` 及 Windows 随驱动提供的 WSL `libcuda.so.1.1`；没有缺失 Linux helper 库的搜索失败。日志中 `cuPvtCompilePtx` / `cuPvtBinaryFree` 动态符号查找报错，但仅靠 LD_DEBUG 的 `(fatal)` 标签不能确定是终止根因：可选 dlsym 失败也会输出这一文本，必须与成功 Native 初始化对照。

这个对照现已完成：`mps-driver-baseline/native-init/` 只加载现有 WSL libcuda 并调用公开的 cuDriverGetVersion / cuInit(0)，没有创建context、分配显存、发射kernel或操作daemon。cuInit返回0 / CUDA_SUCCESS，驱动API版本13030，进程退出0，LD_DEBUG却完整复现同样的两条私有符号 `(fatal)` 消息。实际 `/proc/self/maps` 也确认加载同一个 WSL驱动。因此这两行**不能作为MPS启动失败的致因证据**，也不能据此要求补装Linux GPU compiler或替换libcuda。

静态 ELF 审计保存在 `mps-static-audit/`：control 通过 `cuGetExportTable` 获取内部表后调用内部初始化入口。33 等于 CUDA_ERROR_NOT_SUPPORTED(801) 的低8位只是推测，原始进程没有打印该返回码，不能据此宣称已定位到801。现有证据支持“这个隔离用户态工具与本机 WSL 驱动组合未建立 MPS”，不能进一步区分确切平台限制与版本/内部 ABI 不匹配。没有证据支持继续提取 Linux libcuda/helper 库替代 Windows 提供的驱动；本轮保持该边界。

计划中依赖有效 MPS 的 Native+MPS 和 Nixie+MPS（含 VMM、同步范围比较）目前为 BLOCKED_IN_CURRENT_STACK / NOT_EXECUTED，不伪造性能或兼容性结果。官方工具缺失已通过实际获取和最小启动排除为唯一阻碍。

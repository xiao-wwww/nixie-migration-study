# 环境与最终状态（MEASURED）

Windows 主机上的 Ubuntu-22.04 / biubiu，Ubuntu 22.04.5；Linux 6.6.87.2-microsoft-standard-WSL2。仓库 /home/biubiu/Nixie，HEAD eebf5839a869041e8ee2f342775b4b3041ab2fd0。

RTX 5060 Laptop GPU，NVML 总量8151MiB；Windows/KMD驱动610.74（nvidia-smi工具显示610.53），PyTorch2.9.1+cu128、CUDA12.8，venv /home/biubiu/nixie-test-venv。Rust/cargo1.99.1。原始环境命令输出在 env/20261023-015736-518818/。

Release命令：CUDARC_CUDA_VERSION=12080 RUSTFLAGS='-L native=/usr/lib/wsl/lib' LD_LIBRARY_PATH=/usr/lib/wsl/lib cargo build --release --locked -j 2。build-manifest.json 保存源码diff与二进制SHA256。一次新增诊断代码的编译失败101已保存，修复可见性和Option处理后Release构建退出0；未安装组件。

本轮在采样点观测到的最低物理GPU空闲为3.775GiB、最低WSL MemAvailable为4.887GiB；采样不能排除间隔内瞬态。没有观察到GPU reset或物理OOM。96MiB案例的PyTorch“0 bytes free”来自Nixie覆盖的逻辑cudaMemGetInfo，不表示物理显存耗尽。原始采样包含NVML物理free及主机swap。

最终daemon PID 105819，参数128m/256m/g:0.5/auto-prefetch=false，NIXIE_DIAGNOSTIC_EVICTION和NIXIE_EVENT_TRACE均关闭。注册进程为[]；共享内存134217728bytes。最终GPU空闲5.557GiB，WSL MemAvailable 6.328GiB。详见env/final/。

未更改驱动、系统依赖或共享服务器。sources/同步参考文件未修改。

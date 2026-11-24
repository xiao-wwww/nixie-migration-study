# 新 NVML monitor 的独立审查

仅进行了源码、官方接口文档及CPU mock检查；本审查未调用真实NVML、CUDA、GPU任务或daemon，也未修改helper/driver。审查冻结helper SHA256为 `071f427a59c612110278ec4c4f210d3971b965d311f24661647c336b1e6cd68c`。

**ABI与查询含义。** NVIDIA官方头文件给出的 `nvmlMemory_t` v1顺序为total/free/used，均为unsigned long long；`nvmlDeviceGetMemoryInfo`接收device handle及该结构体指针，UUID函数接收char buffer与unsigned int长度。当前ctypes声明与此匹配；64-bit Linux布局24 bytes、offset0/8/16。v2带独立版本/reserved字段，不能将其结构与v1函数混用。[NVIDIA官方header](https://raw.githubusercontent.com/NVIDIA/go-nvml/main/pkg/nvml/nvml.h)

v1文档规定total=free+used；初稿只检查小于等于，可能接受不完整账目。作者已按独立审核改成相等，并补device_count/probe_pid类型、正值及calls元素结构检查。各字段的不可用哨兵、非法类型、越界或矛盾均不能成为资源观察。[NVML v1结构说明](https://docs.nvidia.com/deploy/nvml-api/latest/api/structnvmlMemory__t.html)

固定加载WSL提供的libnvidia-ml；子进程清除LD_PRELOAD、使用隔离Python、不加载用户site；仅调用初始化、device count/handle/UUID、memory查询和shutdown。父进程要求独立nonce、完整成功返回链、时间包含关系、总查询期限及一次JSON结果。非零NVML返回（含shutdown）、坏JSON/身份、超时或过期均抛错，不返回缓存。GPU/RAM采样低于原1GiB/1.5GiB阈值也抛错。截止时间保证的是迟到结果不会准入；操作系统创建/终止进程本身不能由Python保证绝对实时完成。

**集成结果。** `monitor_cohort.installed`仅临时替换controller资源函数和metadata保存包装，退出时恢复原函数；每次成功或失败query都记录，异常原样上抛。实际allow/launch调用依赖新鲜的resources返回，未知结果无法走后续准入。driver使用新目录、新cohort身份及独立summary；计时不拼接旧monitor结果，旧solo只作为数值真值和保守准入估算。独立 `test_monitor_cohort.py` 10项CPU检查通过，全部NVML/GPU/daemon动作mock，日志 `test-monitor-cohort.log`。

尚有非当前运行路径的证据保护边角：单独误复用installed已有目录时，会先写monitor-identity再因querylog的exclusive open报错。新driver在调用前新建目录且拒绝已存在目录，所以本轮正常执行不覆盖旧cohort；此边角已通知主协调者。未发现阻塞新cohort pilot的准入安全问题。

**边界。** 该值是设备级当前FB内存观察，不是进程级驻留证明或未来分配预留。Windows管理方式会影响解释；官方也明确WSL的NVML查询覆盖并不完整，因此这里只接受实际成功的目标查询，不推广其它字段可用。[NVML设备查询说明](https://docs.nvidia.com/deploy/nvml-api/latest/api/group__nvmlDeviceQueries.html)、[CUDA on WSL限制](https://docs.nvidia.com/cuda/wsl-user-guide/index.html#features-not-yet-supported) 此方法仍需要分阶段准入、保留水位及失败停止，不能证明采样之间从未越界。目标是本机GPU0/RTX5060，不能在多GPU或CUDA设备重映射环境下直接推广。

后续批量相位入口 `batch_phase_analysis.py SUMMARY... --output NEWDIR` 只接收明确封存的summary文件；拒绝重复run、缺源结果和指定validation hash不符，保留失败source状态。待计时cohort结束后执行，不对进行中数据作重汇总/绘图。

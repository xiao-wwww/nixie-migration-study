# WSL GPU 活动与进度：实际结果

2026-10-24，RTX5060 Laptop、WSL2 Ubuntu22.04、Windows driver610.74。所有 GPU 执行由主协调者串行控制；本报告的汇总与图形仅离线读取原始文件。

## 采集能力已经恢复

现有 CUPTI12.8.90（API26）独立订阅与独立 torch profiler 正控失败；官方独立 CUPTI12.9.79、13.3.75 正控均取得真实 CUDA kernel activity。正式15轮对照统一使用13.3.75，API130301，避免混用不同版本的 timestamp 默认时钟。工具未安装进系统或 PyTorch 环境，Windows/WSL 驱动保持原样。详见 `cupti-userspace-isolation.md`。

每轮含16个小型 kernel（每组8个），单CTA、32线程、仅thread0用于算术与globaltimer采样；应用显式缓冲区每进程524352 bytes。双进程都有真实 PID、GPU UUID、源码/cubin hash、API binding 和数值校验；Nixie 的 malloc、launch、memcpy、free、synchronize 都确认通过 sidecar。CUPTI记录包含 PID、context、stream、correlationID、start/end，保存原始 activity buffer 与丢包计数。每个配置3轮，全部 `VALID_CUPTI_ACTIVITY_AND_DEVICE_SAMPLES`，没有缺失数值结果、丢弃记录或采集API错误。

## 15轮结果

表中的交集是整轮8对kernel活动区间的累计值；不是吞吐、利用率或同时执行时长。

| 配置 | CUPTI活动区间交集，三轮(ms) | 自有短进度样本区间交集(ms) | 可支持的观察 |
|---|---|---|---|
| Native，同一stream | 0 / 0 / 0 | 0 / 0 / 0 | 顺序负控通过 |
| Native，两条stream | 79.368438 / 79.338416 / 79.332481 | 79.343104 / 79.308928 / 79.305728 | 正控取得重叠kernel活动记录与密集交错进度 |
| Native，两进程 | 17.379194 / 64.065243 / 46.298189 | 0 / 0 / 0 | kernel存续区间可相交；短进度样本呈交替 |
| Nixie，两进程，1 slot | 0 / 0 / 0 | 0 / 0 / 0 | 本探针在此配置下顺序运行 |
| Nixie，两进程，2 slots | 1.955937 / 18.114723 / 75.016149 | 0 / 0 / 0 | 允许两个kernel存续区间相交；未观察到短进度区间相交 |

这些结果不能写成“2 slots 已实现两个进程同时占用不同 SM 计算”。每个kernel的start/end包含可能的暂停；记录中的 `%smid` 也不能消除未采样时间内的抢占。两进程的0短进度交集只描述当前阈值与当前探针，不能证明全时间段不存在任何同时执行。完整逐kernel CSV与每个算术样本保留，便于后续用有独立校准的设备跟踪再验证。

没有用本微型诊断的延时外推真实 PyTorch 应用吞吐；没有由多进程注册、kernel区间交集或低内存工作负载推断 Memory Migration / Temporal Multiplexing 已全部成立。

## 时钟校准的证据和限制

每个collector前后各32次 `cuptiGetTimestamp` 由主机 monotonic 调用边界夹住；kernel按唯一correlationID与冻结程序的发射顺序对应。每条stream的映射一致，单stream与双stream控制使用真实stream ID区别。

新增离线 `empirical-clock-fits.json` 为每个进程及整组进程拟合 globaltimer 与 CUPTI kernel中点的仿射关系，报告频率差、最大残差、RMSE，并保留精确整数时间原点避免大时间戳浮点丢精度。这是已有记录上的一致性诊断；样本内残差不能充当独立外部误差上界。主机查询bracket也只约束查询时刻，不界定GPU时间插值误差。因此带严格校准误差保证的跨进程“同时执行”结论仍为 UNKNOWN。

## 独立复核及证据索引

`audit_overlap_evidence.py` 不导入原worker的校验函数，使用2×2整数矩阵幂、模2^64独立重算所有存储算术样本，并核对 `.cu` / `.cubin` SHA256。最终复核50份worker结果、1,853,412个样本，全通过，包含独立12.9正控。早期v1 emitter异常的失败运行原样保留，不能计入成功样本；v1、v2及最终v3源码hash与变更历史均已保留。

- canonical `cupti-runs/20261024-030829-*` 至 `20261024-030920-*`：正式15轮，完整daemon、runner、stdout、配置、源码快照、activity buffers、sample结果。
- `overlap-analysis/cupti15/summary.csv` / `summary.json`：15轮可机器读取汇总。
- `overlap-analysis/cupti15/empirical-clock-fits.json`：每轮、每进程和联合时钟一致性诊断。
- `overlap-analysis/cupti15/device-progress.png` / `.pdf`：固定展示每配置第一轮、第一个round的真实进度点；灰条为可含暂停的内部kernel区间。不得把此选定小窗口代替整轮统计。
- `overlap-audit/independent-checksums-final.json`：最终独立checksum和二进制身份复核；中间审计原件也保留。
- `overlap-runs/`：先前不带CUPTI的15轮有效Native/Nixie样本，以及被排除的三个v1脚本失败样本；供检验采集工具影响，未将两组延时混合作性能结论。
- `mps-runs/20261024-0300-isolated`：官方隔离MPS用户态最小启动失败，未建立server/client；该阻塞与GPU活动采集能力已恢复是不同结论，详见 `mps-wsl-feasibility.md`。
- `mps-driver-baseline/native-init`：成功cuInit也出现相同私有符号loader消息的控制证据，排除由该消息直接推导MPS失败根因。

全部路径相对于 `/home/biubiu/nixie-experiments/wsl-completion-20261024`。三组原始运行及本节分析已复制到本轮 Windows artifacts，每个镜像文件逐一比较SHA256，收据在 `review/overlap-mirror-manifest.json`；主协调者再生成全部实验统一manifest。旧实验和 sources 不被改写。

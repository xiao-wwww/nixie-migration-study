# Nixie Work 接续检查点

检查点日期：2026-10-24，Asia/Shanghai。覆盖范围：Windows 与 WSL2 复现、Research A/B/C、研究缺口审计、cuBLAS 与真实应用支持、退出修复、容量对照和设备活动验证。实验结果截止于 `nixie-wsl-completion-20261024` 的封存；本检查点整理没有新增 GPU 实验。

## 1 接手者先读结论

**当前研究判断是 INCONCLUSIVE，尚未进入 G5。** 已经证明受支持配置中的多进程注册、若干实际迁移与恢复路径、真实应用数值正确性和退出取消处理。尚未充分证明物理显存容量优势、稳定的混合应用端到端优势，或两个进程在同一时刻使用不同 SM 执行。不要把运行许可数量、进程存活重叠、kernel 存续区间相交、完整状态生命周期重叠混成同一种证据。

最需要继承的发现如下。

1. 最早的双矩阵目标已完成。两个 1024×1024 CUDA 计算任务分别得到 1024 和 2048，均退出 0；观察窗口内多次记录 `2 procs`，结束后回到 0。损坏的 `PYcat` 脚本已干净覆盖并通过语法检查。该结果证明注册与受控计算，不单独证明迁移或设备同时执行。
2. Research A 的分配规模与物理 buffer 数量模型改善了所定义的迁移服务时间预测；Research B 在同时间片 FIFO 对照下减少迁移量，但没有优于 bytes-only 的完成时间。不能把预测精度或字节下降直接当作应用收益。
3. Research C v3 已实现分组准入、全组暂停、Host submission lease 与受控迁移。旧报告中的“C 尚未实现”是历史状态，已被后续版本覆盖。旧约 49.67% 的提速受人为 5ms 停留和比较条件明显影响，不能归因于已证实的 GPU 空间并行。
4. cuBLAS 六个 LP64 入口已补上有界 typed wrapper；Pythia-14M 和 MNIST 训练在固定单线程、primary-context、FP32 eager 配置下通过完整结果验证。较早 cuBLAS 阶段的五轮完整模型/Adam 搬移与较后 WSL 阶段的五轮退出修复回归是两组不同实验，不要合并成同一个“五轮”。
5. 退出阶段失败已用新诊断定位到一次 CUDA 枚举返回 `CUDA_ERROR_DEINITIALIZED=4`；原先两轮没有细分日志，不能给旧记录补造同一错误码。当前处理保留失败事实、等待 OS 确认死亡，并禁止错误的后续提交或迁移授权。失败取消不是成功同步，也不是复制成功。
6. 新监测下的两宽度容量组已经完成：Nixie 12/12 通过，Native 9 次通过、3 次启动前安全拒绝；这些点没有显示 Nixie 相对 Native FIFO 的端到端时间优势。Native 缓存控制也表明静态拒绝不等于物理容量耗尽。
7. 两次混合窗口失败不是简单的请求长度不足。低优先级后台一次 20MiB memory/yield 请求等待约 41.337 秒，直到 interactive 前台退出才被选中；恢复时记录无需迁移。独立的相同优先级 Hybrid 诊断观察到 10.617872886 秒完整训练状态共同窗口，与 9 个前台请求的实际服务区间相交。其 Temporal 对照因主机内存低于安全阈值中止，不能用于速度排名。
8. WSL 的 CUPTI 采集能力已恢复。15 轮统一 CUPTI 13.3 对照有真实设备活动与数值结果；两进程长 kernel 区间可以相交，但短进度样本没有观察到相交，跨进程独立时钟误差界仍不足，SM 同时执行保持 UNKNOWN。

**不要把当前状态写成“除了 5090 其余全部验证通过”。** 仍有高压力监测、主机 RAM、有效 MPS、UVM/TGS、选择性暂停协议、精确 Quilt 期刊来源、强基线和正式混合统计的不同阻塞。用户最近的明确方向是先完成现有 WSL 可做部分；本轮没有新建 RTX 5090 服务器连接。

## 2 阅读顺序和证据优先级

建议接手顺序：本文件 → 人类阅读版 Word → 最新阶段 `README.md` → `review/research-decision.md` 和 `review/plan-coverage.md` → 具体问题的原始 run、所选验证报告和对应源码快照。

当前继承的指导计划是用户指定的 `D:\wsy\Documents\PAPERS\Nixie\new_Astra_ver\Nixie_Work_研究缺口与可行性验证执行书.md`，版本2026-10-23 v1.0；实验时副本在最新主包 `nixie-wsl-completion-20261024/reference/guiding-plan.md`，早期gap-study另有`configs/guidance-plan.md`。计划提出G0至G4证据关口及条件式G5，不表示每个条目已经执行或已获结论。本检查点的结果表和失败分母用于报告实际完成情况，接手时仍应区分用户指示、计划中的建议与历史实验事实。

证据优先级为：固定版本原始日志及数据、对应源码与二进制、独立检查器及其输入收据、阶段报告、计划和解释。历史报告中的时间词、PID、支持范围必须按所属阶段解读。旧失败、旧检查器结果及后来的显式校正版本都保留，不用后来 PASS 覆盖原始 FAIL。

本文件引用的相对证据路径主要位于 `../evidence/key/<原阶段目录名>/<原相对路径>`。这里是便于检查的关键子集；未选入子集的大日志仍完整保存在对应原始 ZIP 中，不能把“未复制到 key 子集”理解为丢失。总包的库存和逐文件清单给出准确成员路径、来源和 SHA256。

主要入口：

- [最新阶段总报告](../evidence/key/nixie-wsl-completion-20261024/README.md)
- [最终容量与混合分组](../evidence/key/nixie-wsl-completion-20261024/review/final-capacity-characterization.md)
- [G4 研究判断](../evidence/key/nixie-wsl-completion-20261024/review/research-decision.md)
- [计划覆盖](../evidence/key/nixie-wsl-completion-20261024/review/plan-coverage.md)
- [服务器 checkpoint1 继承](../evidence/key/nixie-wsl-completion-20261024/review/server-checkpoint1-inheritance.md)

## 3 环境与不可误用的路径

以下是最后一次实验及封存时的已核验环境，不代表未来会话已自动连接或授权同一设备。接手时先做现场只读检查。

| 项目 | 已记录值 |
|---|---|
| Windows 项目镜像 | `C:\Users\wsy\.codex\.chatgpt-projects\g-p-6ac77216a6748191a1366b0ecbff35d8` |
| WSL 发行版与用户 | `Ubuntu-22.04`，`biubiu` |
| 实际代码仓库 | `/home/biubiu/Nixie` |
| GPU | RTX 5060 Laptop，8151MiB，约 7.96GiB |
| GPU UUID | `GPU-0f63e836-56e0-8291-5916-408b84e513b7` |
| Windows 驱动 | 610.74 |
| Rust | `rustc 1.99.1 (58cf8f9c3 2026-10-13)` |
| PyTorch | 2.9.1+cu128，CUDA runtime 12.8 |
| 基础 PyTorch Python | `/home/biubiu/nixie-test-venv/bin/python` |
| 真实应用 Python | `/home/biubiu/nixie-experiments/gap-study-20261023/apps/venv/bin/python` |
| 最新 WSL 原始证据 | `/home/biubiu/nixie-experiments/wsl-completion-20261024` |
| 最新 Windows 镜像 | `C:\Users\wsy\.codex\.chatgpt-projects\g-p-6ac77216a6748191a1366b0ecbff35d8\artifacts\nixie-wsl-completion-20261024` |
| WSL 访问实际执行脚本 | `/mnt/c/Users/wsy/.codex/.chatgpt-projects/g-p-6ac77216a6748191a1366b0ecbff35d8/artifacts/nixie-wsl-completion-20261024/scripts` |
| 新 checkpoint 报告目录 | `C:\Users\wsy\.codex\.chatgpt-projects\g-p-6ac77216a6748191a1366b0ecbff35d8\artifacts\nixie-checkpoint-20261024\reports` |

重要路径陷阱：最新 WSL 原始目录下的 `/home/biubiu/nixie-experiments/wsl-completion-20261024/scripts` 是一次旧复制失误留下的**普通文件**，不是实际脚本目录。实验一直从上表 Windows 挂载的 `scripts/` 目录执行，原普通文件的内容和 SHA256 已作为 `packaging-preserved-canonical/scripts.raw-file` 保存。不要把文件覆盖成目录，也不要认为它包含所有执行脚本。详见原包 `review/canonical-scripts-path-collision.json`。

项目 `sources/` 是同步参考资料，保持只读。实际仓库保留用户和各阶段已有 dirty 改动；没有替用户 reset、clean、commit 或 push。本轮没有修改驱动、安装机器级依赖、结束非本实验任务或使用共享服务器。

## 4 当前代码身份与恢复状态

最新 release 构建目录为 `builds/20261024-044351-008621`，源码快照为 `source-dead-admission-fixed/`。之后新增的是实验编排、检查器、分析、图和报告，未再修改 Rust runtime 或用旧二进制冒充新构建。

| 身份 | 值 |
|---|---|
| HEAD | `eebf5839a869041e8ee2f342775b4b3041ab2fd0` |
| 当前完整 tracked diff SHA256 | `de47c3211b250989d58ac3be4e84732523330304c6438375254b819a8a0bd597` |
| `target/release/nixie` SHA256 | `59fee76e6dd47c14a9229971d261ec99ebb0e7942e64d5d9cdd0fba7f2689508` |
| `target/release/libnixiesidecar.so` SHA256 | `412eadcc9f461be35ec273e8ac37ef0ddd8ac7a3659bd6dbba3e31fd8dfa2a40` |
| 未跟踪 `hybrid.rs` SHA256 | `98d467c68f010c471bc87a579dda676fd9c14aa56ad3268c997be9769b53b20e` |
| 未跟踪 `research.rs` SHA256 | `e2238225f072542f77fcc099b6f740c174b7d3ea6252036ded109fe35817ad46` |
| 未跟踪 `intercept_cublas.rs` SHA256 | `9621a4d09c895a6914058ae659d1673c00b8e12d0fed04e8ac9af7260c86f8c0` |

三项未跟踪文件分别位于 `src/daemon/src/runtime/schedule/`、`src/daemon/src/runtime/schedule/`、`src/sidecar/src/`。只保存 `git diff` 不足以恢复当前源码，必须一起使用源码快照、未跟踪文件和构建清单。

最后的环境检查确认：一个普通 daemon、0 个注册客户端、命名 SHM 存在且没有 deleted、正在运行的 daemon 可执行文件哈希与测试构建一致，31 个源码快照文件校验一致。记录中的 PID `1286289` 只是历史身份，接手者不得直接向该号码发信号。

恢复配置：

```text
--shmem 128m
--hostmem 256m
--device-limit g:0.5
--auto-prefetch false
LD_LIBRARY_PATH=/usr/lib/wsl/lib
```

研究调度、诊断迁移、显式 managed budget、事件追踪、HostMem burst 覆盖和故障注入等开关均关闭。普通模式的 `--hostmem 256m` 是基础池，原默认额外 burst 为 1024MiB，所以 `status` 显示总容量 1.25GiB 是预期行为。研究容量轮显式设 `NIXIE_HOSTMEM_BURST_MIB=0`，不能把其 256MiB 总池和普通模式 1.25GiB 混淆。

最终 CPU 证据套件为 **395/395 PASS**，前后 161 个 Python 脚本哈希一致。该数字只表示 CPU 工具、协议/监测/聚合边界检查，不增加 GPU 分支实测覆盖。

## 5 阶段演进与继承关系

各阶段使用不同源码、工作量、监测器及统计定义，以下运行数不能相加后当作一个统一成功率。

| 阶段 | 已实际完成 | 主要边界与后续覆盖 |
|---|---|---|
| 最初双进程复现 | `20261023-012537`，30 秒计算加 10 秒观察，Task1=1024、Task2=2048、退出 0/0，多次 `2 procs` | 只证明注册与正确性；损坏脚本 SyntaxError 单独留存 |
| 研究执行包 | 53 组记录，51 PASS、2 FAIL；13 组正向诊断迁移，含 6 组全驻留往返；1136 次配对成功 buffer 操作 | 显式诊断 GPU→SHM→HostMem→SHM→GPU，不能称原版自然压力自动迁移 |
| 自动驻留与 Research A/B | 89 个运行记录，87 PASS、2 FAIL；自动 managed-residency 原型、五轮固定基线、三轮混合 pilot、六轮各策略调度消融 | 固定小负载及受控逻辑预算；成本模型服务时间不等于关键路径；当时 C 尚未实现 |
| Research C | 35 轮正常负载为 33 PASS、2 FAIL；最终 v3 同版本 25/25 PASS，其中正式三策略各 5 轮 | 已实现受控 Hybrid；六份当时 profiler 无 CUDA activity，设备状态当时 UNMEASURED |
| gap-study checkpoint2 | 两批各 30 轮归因；13 轮真实应用 pilot，含校准、性能及 checkpoint 正确性 | 原生小应用和继承 v3；当时 cuBLAS 覆盖缺口尚未解决，后来被独立 cuBLAS 阶段补齐 |
| cuBLAS 与真实应用 | 6 typed 入口、原生和全驻留对照、9 轮 112MiB 预算、5 轮完整模型/Adam 回收恢复、6 类预期拒绝 | 固定配置支持，不是全 CUDA 透明支持；完整状态实验依赖合成占位任务，不是物理容量收益 |
| 本轮 WSL completion | 退出修复、HostMem/Storage/SHM 修复、真实宽 MLP 容量、缓存控制、混合窗口、优先级诊断、CUPTI 设备活动 | 两宽度正式对照完成；高点、完整混合性能与若干强基线仍有明确阻塞 |

历史语义更新必须保留：Research A/B 早期曾把清理中的 DEINITIALIZED 转成 `AlreadyFreed`；当前版本已收紧为不保证静止的失败、元数据保留和 OS 死亡确认后的取消。旧报告描述旧实现，不是当前规则。Research C 早期“cuBLAS 未覆盖”和“CUDA activity 无法采集”也分别被后续有界 cuBLAS 与 CUPTI 13.3 实测更新，但不能因此外推整个 API 或平台都受支持。

## 6 Research A 和 B 的已知结果

Research A 模型以 bytes 和物理 buffer 数量预测成功逐 buffer 操作耗时之和。训练集来自旧诊断运行，按整个运行留一验证；Research B 测试数据没有回灌拟合。独立 Research B holdout 中，allocation-aware 的 GPU→SHM WAPE 为 10.23%，SHM→GPU 为 6.06%；对应 bytes-only 为 57.28% 和 51.26%。这是预测目标上的改善，不包含 victim 迁出、所有层级跳转或完整排空/恢复关键路径。

Research B 三任务各 96MiB、400 次更新；每策略六轮；实验策略固定相同 250ms cooldown。FIFO 完成中位数 9.781 秒、迁移 5260MiB；allocation 为 9.191 秒、3106MiB，即迁移下降 40.95%、完成时间下降 6.03%。但最长许可等待中位数从 739.1ms 升到 1676.6ms；bytes-only 为 9.119 秒，优于 allocation 的完成时间。不能宣称 allocation 全面胜过强基线。

完整结果在 `nixie-auto-residency-20261023/README.md`、`research-a/` 和 `research-b/`。这些结果有保留价值，但当前候选研究问题不能只由“预测更准”或“迁移字节更少”支撑。

## 7 Research C 与旧加速的归因

v3 正式工作量为三任务各 96MiB、16MiB buffer、每任务 500 次 elementwise 更新，每轮同步并停留 5ms。Temporal 与 Hybrid 同协议、FIFO、250ms、288MiB managed budget，分别最多 1 和 2 个许可。每策略 5 次的中位完成时间：Native 3.168 秒、Temporal 10.652 秒、Hybrid 5.362 秒。Hybrid 相对 Temporal 下降 49.67%，但相对 Native 仍慢 69.23%。Native 没有相同的 Nixie 逻辑预算，不能当作相同物理 cap 对照。

最终 v3 的 2652 次正字节 GPU↔SHM 复制、690 次全组 Stop 等是该版本的协议证据，不属于后来任何新选择性暂停协议。许可=2 不等于设备同时执行；当时最小采样物理空闲为 5006MiB，未建立真实物理压力。

gap-study 的清洁归因复核进一步显示：288MiB 预算、有 5ms 停留时下降 48.47%，去停留后为 18.06%；512MiB 无迁移条件下，有停留仍下降 49.91%。因此不能把旧约一半的改善全部归因于迁移减少，也不能把它全部归因于 sleep 后宣称其余机制没有作用。两个 30 轮 cohort、原始记录和 `02_attribution.md` 独立保留。

## 8 cuBLAS 和真实应用支持的准确范围

六个 typed LP64 入口是：`cublasSgemm_v2`、`cublasSgemmEx`、`cublasSgemmStridedBatched`、`cublasGemmEx`、`cublasGemmStridedBatchedEx`、`cublasLtMatmul`。外层持有 Host submission lease；库调用返回并不等于 GPU 完成，暂停仍依赖 primary-context 同步排空。

初次探针发现 PyTorch 虽绑定 sidecar，但 `RTLD_NEXT` 找不到局部加载的原 cuBLAS。修复使用已加载固定 SONAME 的 `RTLD_NOLOAD` 查找，核验 DSO 路径并保留 handle；没有全局拦截所有 `dlsym` 或 `cuGetProcAddress`。原失败与构建日志保留。

正式小应用：固定 revision 的 Pythia-14M，FP32 eager，24 请求、每请求 16 token；MNIST MLP 784→256→128→10，Adam、batch128、4096 步。Native 与 Nixie 同 seed、确定性配置、关闭 TF32，并显式关闭 autograd 多线程。全部 token、逐 token 完整 logits SHA256、全部 loss、模型/Adam hash 和准确率逐项匹配，正式轮最低准确率 97.67%。checkpoint 保存模型、优化器和 CPU/CUDA RNG，重建对象后继续并与连续运行一致。

cuBLAS 阶段两个主要状态归因结果不可合并：112MiB managed budget 的 9/9 应用与协议通过，但没有命中记录的模型/Adam 存储，状态归因为 INCONCLUSIVE；100MiB budget 加固定 100MiB 合成占位任务的五轮，才逐存储证明 LLM 76 个参数、训练 6 个参数与 12 个 CUDA Adam 状态完整双向搬移。五轮共有 2331 次配对成功复制，1274 次与记录的真实状态相交。该阶段最低采样物理空闲约 5.47GiB，不能用它证明真实物理容量收益。

在已核验配置中，多进程注册最高达到 3，所有真实应用 PASS 轮合计核验 814,492 次 cuBLAS 调用。6 类预期拒绝与普通模式、算术、迁移回归单独记录。不支持范围包括未核验的 cuBLAS 族、`_64`、静态或显式 DSO 调用、任意 Driver API、cuDNN、NCCL、多 Host 提交线程、非 primary context、CUDA Graph/capture 等；“测试过六入口”不是“所有 CUDA 入口都已安全拦截”。

## 9 两轮退出异常与后端修复

### 9.1 退出同步诊断

原异常为 cuBLAS 阶段 `20261024-021912-076708` 的训练进程和 `20261024-022033-378748` 的 LLM 进程。旧日志把枚举、retain、选择、同步和 release 的失败统一写成 `sync_success=false`，没有具体 CUDA 错误码。不能追溯断言旧两轮都是同一 CUDA 调用失败。

新诊断轮 `20261024-023932-370704-nixie-seed22-pressure100` 捕获 sequence69 在 `device_enumeration` 返回码4，即 `cuDeviceGetCount` 处失败，尚未执行 `cuCtxSynchronize`。该实测支持驱动关闭窗口与异步 Disable 竞争的机制，而不是训练矩阵计算已算错。

修复后，同一进程失败后的 Enable/再次 Disable 拒绝；不再反复调用正在退出的 CUDA；失败事件仍为 false。daemon 只在 OS 确认进程死亡后取消该成员，并从后续迁移授权集合排除。若仍活着或证据不符，保持失败关闭。五轮独立真实应用回归通过，其中包含 limit=1 对照和 checkpoint 恢复。

首个修复后轮 `025014-688896` 的原结果 FAIL 来自同时输入 daemon stdout 和 trace，导致同一取消事件被重复计数。原 FAIL 留存，单一原始事件流的独立复核另存 PASS；没有通过自动去重抹去真实重复事件。

### 9.2 迁移及资源修复

| 问题 | 当前处理 | 必须保留的边界 |
|---|---|---|
| DEINITIALIZED 被误当 AlreadyFreed | 返回不保证静止的 Failure，保留 allocation/event 等元数据；不确定 DMA 资源隔离到 OS 死亡 | CUDA 码4本身不是死亡证明，不把取消记作正字节复制 |
| HostMem 池计额、借还和 buffer 长度 | 修复空闲池重复计额、借用单位、归还边界与不安全长度累积；研究轮显式 burst=0 | 默认基础256MiB之外仍有1024MiB burst；不能仅看CLI基础值 |
| Storage 读写顺序与失败清理 | 完成实际 I/O 后再移除源元数据；处理失败写入 extent 和 set_len 清理 | 任意 I/O 错误的完整 RAII/事务恢复仍未完成，失败关闭时可能残留信用或缺失 Host 源 |
| SHM ready 过早发布 | 只有显式 producer 成功完成才发布 ready；drop、失败、取消不发布 | 原 `032531` FAIL 保留；原日志证明的是顺序错误，不自动证明已发生数值损坏 |
| D2H 与退出竞争 | 已提交失败和未提交取消分开；可有限等待 OS 死亡，取消为 zero-copy/no-ready；worker 排空后才继续 | live failure、身份不符或错误协议不豁免 |
| 已死亡候选准入 | 在查找及必要 await 前后复核死亡，移除准确候选而不发 Enable/DMA | 新 `hybrid_admission_cancelled_os_dead` 分支本轮实际 trace 命中0，仍只有新增 CPU 分支覆盖 |

`20261024-040544-476320` 自然触发一次 submitted D2H 在销毁 migration event 时返回码4，约 122.574281ms 后确认 OS 死亡，另有未提交取消。不是主动 DMA 故障注入，也不是所有退出异常都被归类成成功。原独立检查 FAIL 与显式后续版本校正同时保留。

最后八个 direct-monitor cohort、共43个attempt的终止审计保留53条显式取消：旧 `043343` 的36条不满足严格审计，另17条位于4个run获精确接受，其中submitted3、未提交14。这个53不是全项目历史取消总数，早期040544调参自然触发另行记录。不能写成“53条全部通过”，也不能用这些D2H取消替代从未触发的新候选准入guard。

证据入口：`review/exit-sync-audit.md`、`review/dead-owner-transfer-cancellation.md`、`review/backend-readiness-independent-review.md`、`review/storage-failure-boundary-review.md`、`review/final-phase-terminal-audit.md`。

## 10 真实容量实验和对照

### 10.1 工作量与预算口径

宽 MLP 使用真实 MNIST 数据，结构 784→W→W→10、FP32 ReLU、Adam foreach=False、batch128、TF32关闭、单 Host 线程。当前正式组每任务64步，以完整有序 loss、初始/最终模型与 Adam hash、2048样本评估及准确率门验证；初始化、阶段等待、最终评估和分块 hash 都计入端到端完成时间。

参数量为 `P=W²+796W+10`，参数、梯度和 Adam 记录的联合状态量为 `16P` 字节。普通容量 worker 的梯度主要通过存储 inventory 记录，不能写成普通每轮都独立 hash 了完整梯度；专门的 cache-aware 控制另有梯度 hash。

Native operational 容量定义为该轮初始 NVML free 减 1GiB 安全余量，常约 5.1GiB。Nixie 的 4096MiB 是 managed VMM 大块全局预算，另有小分配、context 和库等非 managed 开销，384MiB/client 只是预审 allowance。二者不是同一个物理 hard cap；`sum solo peak / C` 也是保守压力代理，不等于同时真实需求。

研究容量配置为 managed4096MiB、SHM2048MiB、HostMem256MiB、burst0、q250ms、max_active1或2。监测门限保持 GPU free≥1GiB、Host MemAvailable≥1536MiB、每次控制查询≤3秒且必须新鲜。4096MiB 的代码 guard 不是 GPU 硬件最大值。

### 10.2 完整的同版本结果

PERSISTENT_NVML_V2、最终同构建、独立 seed 对41/42、43/44、45/46，每格3次新进程运行中位数，单位秒。

| W | Native FIFO | Native 并发 | Temporal 1许可 | Hybrid 2许可 |
|---|---:|---:|---:|---:|
| 8192 | 13.503 | 12.551 | 16.036 | 15.413 |
| 10240 | 17.076 | 3次启动前安全拒绝 | 27.597 | 35.188 |

新 Native phase 12行中9 PASS、3 NOT_RUN_SAFETY；Nixie phase12/12 PASS。没有显示 Nixie 相对 Native FIFO 的完成时间优势，Hybrid 也未在两个宽度一致快于 Temporal。这是三次重复的仪器化描述性结果，不是稳定尾部、显著性或生产吞吐结论。不能减掉初始化、hold、评估或 hash 成本后再宣称完整端到端优势。

旧监测下的等预算调参为10/50/100/250ms各一个候选，两种策略均选250ms；选择规则在新组之前冻结。它是新组的固定参数，不是新监测条件下重新证明的最优值。混合任务seed20/21复用了调参数据，不能冒称完全 held-out。

### 10.3 大状态与缓存控制

`20261024-035903-841338-hybrid-terminal-d2h-gate-w12288-s20-n2` 为32步独立可行性门：完整应用数值、独立协议和后端顺序通过，两任务真实训练状态5,144,838,464字节，约4.79GiB。观察到 HostMem 和磁盘迁移，端到端159.333秒，最低采样GPU free2,011,168,768字节。这个数字不是两份独占峰值之和约7.65GiB，也不是超过整卡7.96GiB的证明；评估/hash尾部很长，不代表吞吐优势。

三轮 Native cache-aware W10240 控制保留模型、Adam、梯度 hash 和24个存储身份，释放约886MiB inactive cache，真实状态3.368GiB有共同生命周期。计算顺序为 A 保留状态→B完成退出→A继续，属于应用协作的串行计算，不是后台同时算。它已经足以削弱“Native保守准入拒绝而Nixie能跑，因此Nixie获得物理容量收益”的推论。

### 10.4 高压力停止

原监测高点两次因 GPU CLI 查询超过3秒停止；DIRECT_NVML_V1高点又超时。最终 PERSISTENT_NVML_V2 使用预初始化隔离进程、逐请求seq/nonce/UUID、固定3秒门和不可复用的过期读数，仍在 `050624-980341` 出现 `combined_query_stale`。该次 NVML MemoryInfo 调用本身约0.26ms，父进程后续处理使读数超过新鲜度门；具体 I/O 与调度贡献尚未分离，不能写成已确认CPU饱和或NVML调用慢。

W12288正式计时及三任务升级因此 `BLOCKED_MONITOR_PRECONDITION`。三任务预设计状态7,717,257,696字节、约7.187GiB，**没有 GPU 执行**；CPU_READY不等于实验成功。不得为覆盖计划放宽安全线、使用旧读数、无限重试或强迫OOM。

## 11 混合应用与优先级诊断

混合任务是一个 Pythia 前台加两个 W10240、各32步的训练后台。外部到达由冻结时钟产生，不等待系统完成后才发下一请求；记录排队、首token、decode、完整结果及训练阶段。

| 轮次 | 原始计算与退出 | 目标窗口 | 整组处理 |
|---|---|---|---|
| 新24请求 Native 12轮 | 12/12 PASS | 作独占前台与FIFO参考 | 独立完整组 |
| `052829-705276`，24请求 Hybrid | source PASS，退出均0，数值/后端通过 | 前台20.622秒结束，完整训练状态21.684/25.962秒才建立 | 独立 INCONCLUSIVE；phase在1/12停止，11点未执行 |
| `053557` Native参考与`053707` Hybrid，48请求 pilot | 两轮source PASS | Hybrid仍没有前台与两完整训练状态窗口 | phase FAIL；后续Native12+Nixie12共24点未执行 |
| `054643-288046`，相同优先级 Hybrid | source、独立、后端、active-window全PASS | 两完整训练状态于约4.890/9.673秒建立，共同10.617872886秒，9个实际服务请求交集 | 只作独立归因probe，不进入正式性能 |
| `054759-914332`，相同优先级 Temporal | source/独立FAIL，LLM=-15、train0=1、train1=1 | RAM安全线触发，应用未完成 | 后端顺序PASS不改整轮FAIL，不作速度排名 |

48请求设计保留原每请求16token，uniform间隔1000ms（47秒到达跨度）、burst间隔4000ms（44秒跨度）；LLM90秒、cohort180秒截止时间不变。没有根据结果不断延长到PASS。

直接trace显示低优先级训练的20MiB `YieldThenRequestSchedulingAndMem` 在48请求轮等待41.336661967秒，到LLM确认退出后才被选中；24请求轮同类等待16.818827339秒。恢复时记录有余量且 `No migration needed`。现有普通请求的老化与空槽规则不覆盖该低优先级yield路径，且runner要等train0完成首步、建立Adam状态后才启动train1。不能仅归因为前台请求结束太早，也不把有限观察外推成无限饥饿。

相同优先级诊断只改训练优先级为interactive，未改Runtime、时序或安全门。Hybrid单例支持固定配置中的准入阻塞归因；逻辑状态和Host服务交集仍不等于设备共驻计算。Temporal时 MemAvailable=1,563,041,792B，低于1,610,612,736B；GPU free仍2,050,936,832B。主机RAM取消不等于GPU OOM或数值错误。两个probe整体phase为FAIL，不解封原先24个正式点。

## 12 GPU活动与服务器 checkpoint1

原CUPTI12.8.90/API26在Native也返回INVALID_DEVICE的记录保留。官方隔离的12.9.79、13.3.75已取得真实活动；正式15轮统一13.3.75/API130301，未更换系统或PyTorch中的驱动/库。每种配置3轮，每轮16个已标识kernel，保存PID、context、stream、correlation、GPU UUID、源码/cubin hash、原始activity buffer及丢包计数。

| 配置 | 三轮CUPTI kernel存续区间交集 ms | 短进度样本交集 | 判读 |
|---|---|---|---|
| Native单stream | 0 / 0 / 0 | 0 | 顺序负控成立 |
| Native双stream | 79.368 / 79.338 / 79.332 | 约79.3ms | 正控取得活动重叠与交错进度 |
| Native两进程 | 17.379 / 64.065 / 46.298 | 0 | 存续区间相交，不足以证明SM同刻执行 |
| Nixie两进程1slot | 0 / 0 / 0 | 0 | 当前探针中顺序运行 |
| Nixie两进程2slots | 1.956 / 18.115 / 75.016 | 0 | 有存续交集，短进度交集未观察到 |

长kernel的start/end可能包含抢占或暂停。跨进程前后时间查询夹逼与仿射拟合是已有记录的一致性诊断，拟合残差不是独立误差上界。0短进度交集也不能证明未采样区间完全不存在同时执行；正式结论仍为UNKNOWN。50份worker结果共1,853,412个算术样本经独立重算通过，不能将这个样本数充当独立运行数。

当前WSL隔离MPS启动退出33，没有建立有效server/client；成功Native cuInit也有相同loader消息，所以不能仅凭该消息定根因或宣布所有WSL都不支持MPS。设备属性为managedMemory=1、concurrentManagedAccess=0、pageableMemoryAccess=0、VMM=1；VMM成功不等于UVM需求分页支持，也不补齐TGS原artifact要求。

项目聊天“服务器checkpoint1”只读继承的用户粘贴结果包含RTX5090 Native+MPS小探针两类kernel各六条，重叠并集82,447,876ns、活动并集82,450,084ns。约99.9973%只针对该探针活动区间，不是程序整体重叠比例或SM利用率。原始nsys/sqlite、源码、PID/correlation映射未取得，本轮没有新服务器连接；它不能补齐WSL证明或Nixie+MPS的VMM/同步/迁移组合验证。

## 13 分母和失败账本

最新聚合明确16个分组、128个容量/混合/cache运行目录；整体证据索引263个目录，包含组件/诊断，不能当成263次独立正式运行。八个后期monitor cohort共有43个attempt，source状态为37 PASS、3 FAIL、3安全拒绝。只有33个正式合格点进入相位统计，即容量21个加Native混合12个；source PASS但实验覆盖不足的轮次和独立probe也被排除。3次安全拒绝没有虚构时长。

| 组 | 计划 | 实际尝试 | 结果与未执行 |
|---|---:|---:|---|
| 旧Native容量 | 36 | 36 | 30 PASS、6安全拒绝 |
| 旧等预算调参 | 8 | 8 | 所选独立版本8 PASS；其中040544原检查FAIL保留 |
| 旧三宽度正式Nixie | 18 | 6 | 4 PASS、2监测FAIL，12未执行；整phase不进性能 |
| 旧Native混合 | 12 | 12 | 12 PASS，独立旧监测组 |
| Native缓存控制 | 3 | 3 | 3 PASS，32步控制，不混64步性能 |
| V1与V2高点pilot | 各1 | 各1 | 各FAIL，不替代正式点 |
| V2 Native容量 | 12 | 12 | 9 PASS、3安全拒绝 |
| V2 Nixie容量 | 12 | 12 | 12 PASS |
| V2 Native 24请求混合 | 12 | 12 | 12 PASS |
| V2 Nixie 24请求混合 | 12 | 1 | source PASS、独立INCONCLUSIVE；11未执行 |
| 48请求窗口pilot | 2 | 2 | source2 PASS；独立1 PASS、1 INCONCLUSIVE；phase FAIL |
| 同优先级probe | 2 | 2 | 1 PASS、1 RAM安全FAIL；phase FAIL |
| 48请求正式Native与Nixie | 各12 | 各0 | 共24未执行，窗口先决条件阻塞 |
| 条件三任务 | 3 | 0 | 监测先决条件阻塞；从未GPU运行 |

重要原失败定位：`025649`/`025903` 为较早RAM安全中止；`032531` 为SHM就绪顺序；`034034` 为退出期间D2H错误；`041433`/`042104` 为旧查询超时；`043343` 为V1查询超时并暴露死亡候选；`050624` 为V2读数过期；`052829`/`053707` 为窗口证据不足；`054759` 为RAM安全取消。具体错误与退出码以原 run 的 `results.json`、`launcher-error.log`、daemon/worker日志为准，短ID只用于检索。

不得仅用exit0判PASS；不得把source PASS当成所有独立检查都通过；不得把后端顺序PASS当作应用完成；不得把NOT_RUN_SAFETY记作实测OOM；不得合并旧新monitor计时；不得用后来修复后的新组填满旧组未执行分母。

## 14 计划关口与强基线状态

| 关口 | 本检查点状态 | 接续含义 |
|---|---|---|
| G0 身份和证据 | 受控环境、构建、源码、归档、恢复均可定位 | 接手仍需现场检查，不能复用历史PID和连接状态 |
| G1 执行与归因 | Host/迁移协议、退出、旧结果归因和设备采集均有相应证据 | SM同时执行、有效MPS组合仍未成立 |
| G2 文献与真实应用 | 七项逐章审计继承；有界真实应用支持通过 | exact Quilt期刊来源不足；支持配置不能外推所有CUDA |
| G3 容量与混合 | 两宽度正式容量完整；缓存和优先级诊断有信息 | 高压力、完整混合性能、强基线与稳态统计未齐 |
| G4 差异判断 | INCONCLUSIVE | 尚不能确立独立研究缺口、稳定端到端收益或论文主线 |
| G5 必要机制 | 未进入 | 不因已完成很多工程任务就直接扩展完整Runtime |

| 基线 | 已测范围或阻塞 |
|---|---|
| B0 独占 | 小应用、18个64步宽MLP独占真值及额外W13312校准；旧时间不混新monitor |
| B1 Native多进程 | 同到达FIFO、低点并发和安全拒绝；另有保留状态的cache-aware控制 |
| B2 原版Nixie | 原HEAD独立构建在variadic open ABI失败；当前修复版不能冒充原版 |
| B3 同协议Temporal | 公平调参及两个宽度各3重复完成；严格混合性能仍不完整 |
| B4 MPS加简单准入 | 当前栈未建立有效MPS，不能把无MPS FIFO改名为B4 |
| B5 MPS加整进程迁移 | MPS与VMM/同步/迁移组合未运行 |
| B5 直接victim-only | 缺共享handle/IPC/peer/callback依赖集合、独立协议和checker；不能删全组保护得到PASS |
| B6 Hybrid全组暂停 | 受控正确性、状态迁移、调参、两宽度完成；同优先级单例只作归因 |
| B7 TGS/UVM | 平台属性、legacy artifact与适配前提未获满足，不用自制近似冒用TGS名义 |

文献判断继承 `nixie-gap-study-20261023/03_related_work_matrix.md` 和 `sources.bib`：Nixie、Valve、MOLT、BLESS、Prism、LithOS、TGS已有章节级比较；Quilt精确期刊全文遭403，同题PAGRUS博士论文补查不能冒充期刊版本。透明、Hybrid、在途保护或框架已有的重算/限流都不能单独列为新贡献。当前只保留“回收独立B时减少无关A停顿”作为候选问题，而不是已证新颖性结论。

## 15 接续顺序和最小解除条件

本节是后续工作建议，不是已执行结果，也不授权忽略现有安全停止规则。

1. **先核验本检查点及现场状态。** 比较归档SHA、源码/二进制身份、普通daemon数量和客户端；发现用户的新改动或任务时保留，不覆盖。新实验使用独立日期目录与新design，旧封存目录只读。
2. **先明确研究范围和简单强基线。** 现有Native FIFO优于已完成容量点，cache控制削弱静态拒绝推论，优先级配置解释了混合窗口缺口。若下一步不能给出可重复的剩余差距，应整理负结果，而不是堆叠Runtime模块。
3. **高点监测是独立工程门。** 若继续WSL高压力，需先改进监测采集与日志处理的时间界限，并对阻塞、乱序、错身份、过期读数、worker退出做CPU反例。新monitor必须另立cohort；在保留3秒新鲜度和GPU/RAM安全线的前提下通过预声明高点pilot，才可能恢复高点/三任务。异步有界日志是待验证方案，不是已完成修复。
4. **混合性能需新的公平设计。** 用明确的优先级和后台进展约束建立相同到达、相同工作量的Native/Temporal/Hybrid对照；需要足够主机内存和经过独立检查的真实服务/完整状态窗口。不能直接拿同优先级Hybrid单例与未完成Temporal算加速；也不能把新设计算作补完旧24点。
5. **设备同刻执行需要独立证据门。** 优先在可授权环境取得共同设备时钟或可独立界定误差的采集，确认server/client与kernel身份；长kernel区间相交仍须区分抢占。当前微探针不外推真实应用吞吐。
6. **MPS与5090是另一个环境分支。** 必须先有实际可用且已授权连接、现场空闲GPU和完整身份；不要猜SSH、默认占卡或复用历史终端文本。先Native单/双stream、普通多进程、MPS客户端，再验证Nixie无迁移及受控迁移，逐步前进。服务器并不能自动解决协议或文献缺项。
7. **选择性暂停先证明依赖，再实现。** 首版需要明确资源所有权、共享handle/IPC/peer/callback范围、在途工作排空与独立检查器；不能删旧checker的active-set条件。只有G4存在可重复缺口和可审查的端到端改善路径，才选择一个必要机制进入G5，并包含最强简单替代与移除机制消融。

所有新GPU试验继续固定安全线、最大时长、预期工作量与失败分母；只清理确认属于本次试验的进程。同步错误、未知DMA状态或身份不确定时保持失败关闭；超时只触发取消，不代表设备停止或内存可立即复用。不要为追求PASS降低门限、延长已失败设计或重写原结果。

## 16 可直接用于接手的只读检查

首先确认自己确实处于用户授权的Windows/WSL环境。若没有连接工具，应如实说明未连接，并按用户允许的方式建立连接；不得用本文件中的绝对路径假称当前可访问。

Windows PowerShell中可先执行只读发行版检查：

```powershell
wsl --list --verbose
```

进入已确认的 `Ubuntu-22.04`、用户 `biubiu` 后，只读核验示例：

```bash
cd /home/biubiu/Nixie
git status --short
git rev-parse HEAD
git diff --stat
sha256sum target/release/nixie target/release/libnixiesidecar.so
pgrep -af '^/home/biubiu/Nixie/target/release/nixie daemon'
LD_LIBRARY_PATH=/usr/lib/wsl/lib ./target/release/nixie status
ls -l /dev/shm/nixie_shm_buffer
```

这些命令不启动GPU工作量、不重启daemon、不清理文件。若状态与本检查点不同，记录差异再决定下一步；不要对历史PID使用kill，也不要直接删除SHM名称。

旧的 `reproduce.py`、`run_*`、`final_state.py`、聚合和封存工具并非全是只读：有些会重建、重启daemon、启动GPU、写结果或写当前指针。不能把“一键重放”当作接手第一步。若需要离线复核，将输出指向新目录，先读脚本及参数；不要向旧sealed目录写新的报告或`__pycache__`。最新脚本实际入口是第3节的Windows挂载目录，不能误用WSL原始目录下那个普通 `scripts` 文件。

## 17 归档清单与完整性

新checkpoint将六个主要原证据ZIP和一个早期concurrent小ZIP分层保存。六个主ZIP也不是完全相同的历史封存制度：research包历史SHA来自后续auto-residency报告，其余阶段有相应外置seal/manifest；早期concurrent小包没有独立历史seal。新checkpoint库存应如实区分历史声明来源、本次SHA/CRC核验和包内原始状态，不能统称七个旧包都已有同样seal。

本次七个原ZIP合计975,669,296字节，已分别核验SHA256与CRC；关键证据子集为613个文件、83,724,693字节。完整来源和核验收据见[归档库存](../metadata/archive-inventory.json)、[关键证据清单](../metadata/key-evidence-manifest.json)与[证据使用说明](../evidence/EVIDENCE_GUIDE.md)。原ZIP在总checkpoint压缩包中作为独立成员嵌入；工作目录可能只保留其源路径与库存，不应据未复制展开判断缺失。

**每个旧ZIP必须解压到独立子目录，不能全部覆盖解压到同一个目录。** 它们的内部顶层不统一：concurrent为`20261023-012537/`，research为`nixie-research-20261023/`，hybrid为`hybrid-20261023/`，auto-residency、gap-study、cuBLAS为文件直接平铺，最新包为`nixie-wsl-completion-20261024/`。库存中的`top_levels`是准确入口。

| 原证据包 | 主要内容 | 已记录SHA256 |
|---|---|---|
| `nixie-research-20261023-evidence.zip` | 初步诊断迁移、原始实验工具与失败 | `955dee4662a04cfe20fff6c4a9f7ddc37b2a4845d6f95e12513029f10a3b2b41` |
| `nixie-auto-residency-20261023-evidence.zip` | 自动驻留、Research A/B、历史C可行性审计 | `c078f59c00262883a016e78fae37c6ab753c1219757d4e5d909514769255639d` |
| `nixie-hybrid-20261023-evidence.zip` | C v1/v2失败及v3最终25轮 | `29dac026b0e475c3956e8806688200485e5eb36d0168334e3abf1e957c6c6d51` |
| `nixie-gap-study-20261024-checkpoint2-evidence.zip` | 归因、原生真实应用、文献、服务器历史衔接 | `9debf047fbc6e076ce10b73ad19fb5a6c166572d4e41a98ff31845eef1756b31` |
| `nixie-cublas-20261024-evidence.zip` | 六入口支持、完整状态迁移与退出前史 | `31b36eaa59f9b4d4e3bef95ec77e5ee19bf66e6f412db92a3344f55beaab8e0a` |
| `nixie-wsl-completion-20261024-evidence.zip` | 最新修复、容量、优先级、设备活动及全部失败 | `7d832f46aa407aa24ca843c34fadd9c890ef53009eb92a849c0a833090faaab5` |
| `nixie-concurrent-20261023-012537.zip` | 最早双矩阵并发注册小包，原位置在concurrent目录内；以下为本checkpoint新核验值，不是历史seal | `ea10f6ecabf6544cf122d256e20a97b948ac6c2ed929430a69b537a82f2e1fec` |

最新主证据ZIP大小631,421,877字节，35,482个成员，ZIP CRC和每个成员SHA256均已核验。其内部清单SHA256为 `9a227ecc11086c5b3e17e6f217b7607dd4e771e81e79023c0b9b3b5257e38187`。清单列35,481个普通证据文件，总计3,077,744,099字节，清单本身另算一个成员。原cuBLAS包在最后封存过程中再次确认未改动。

包装仅排除Python字节码缓存及原版baseline Cargo target构建缓存，原源码、构建命令和失败日志保留。原始canonical与镜像的54处不同字节版本分别保留，不静默覆盖丢失；普通`scripts`文件的路径冲突另有一项映射记录。精确清单以主包 `packaging-exclusions.json`、`evidence-file-manifest.json` 和外置seal为准。

## 18 原始数据和验证入口定位

以下路径均相对最新主包内的 `nixie-wsl-completion-20261024/`；若key子集中没有该项，解开相应原ZIP读取完整文件。

| 要回答的问题 | 首选文件或目录 |
|---|---|
| 这轮使用了什么源码与二进制 | `build-manifest.json`、`source-dead-admission-fixed/`、`builds/20261024-044351-008621/` |
| 结束时是否恢复普通模式 | `final-state.json`、`final-environment/20261024-055020-164599/` |
| CPU检查实际执行了什么 | `final-cpu-validation.json`及其指向的时间戳目录 |
| 原退出异常与诊断定位 | `review/previous-two-exits.json`、`review/exit-sync-audit.md`、`analysis/exit-lifecycle/` |
| D2H死亡取消如何被接受 | `review/tuning8-terminal-audit.json`、`review/terminal-completed-cohorts-final.json`、原daemon trace及任务日志 |
| 容量统计是否丢失败 | `analysis/final-capacity-v1/`下的`design.json`、`aggregate.json`、`cohort-denominators.json`；主包根的`evidence_index.csv` |
| 某轮原始结果和退出码 | `capacity-runs/<run_id>/results.json`或`mixed-capacity-runs/<run_id>/results.json` |
| 某轮验证是哪一版 | 组summary中的`validation_filename`与`validation_sha256`；保留所有旧报告，不能自行挑最新PASS |
| phase实际计划与停止情况 | `direct-monitor-cohorts/<phase_id>/design.json`、`summary.json`、`completion.json`、`error.log` |
| 相同优先级实际服务窗口 | `mixed-capacity-runs/20261024-054643-288046-hybrid-w10240-s20-n2/active-request-state-window.json`及`llm.log`、两训练日志 |
| 优先级等待的源码与trace | `review/mixed-priority-yield-attribution.md`、`analysis/mixed-priority-wait-receipt.json` |
| Host阶段是否被误当Device耗时 | `review/final-phase-terminal-audit.md`、`analysis/final-cohort-phases-v2/index.json`、`analysis/phase-readout-final-v2/` |
| GPU活动是否真采集到 | `review/overlap-results.md`、`cupti-runs/`、`overlap-analysis/cupti15/`、`overlap-audit/independent-checksums-final.json` |
| MPS是否真有server/client | `review/mps-wsl-feasibility.md`、`mps-runs/20261024-0300-isolated/`、`mps-driver-baseline/native-init/` |
| 服务器记录来自何处 | `review/server-checkpoint1-inheritance.md`、`reference/server-checkpoint1-inherited.json` |

最终分析器身份：`scripts/assemble_final_capacity_design.py`明确组成员，`aggregate_capacity.py`核对所选报告与配置，`build_evidence_index.py`保留组件/根目录区别，`plot_capacity_completion_v2.py`只展示合格同组数据。最终推荐图目录是 `analysis/final-capacity-v1/figures-layout-v4/`，旧布局也保留，三组绘图数据逐字节一致。新旧监测、旧调参与新评估、原生独占与含两训练的完整工作量必须保持分开。

## 19 本检查点的接续摘要

可继续使用的基础是受控协议、真实应用验证工具、完整失败账本和可审计迁移/退出证据。当前最有区分力的后续工作是补足简单强基线与可重复真实混合缺口的证据，并先解除具体的监测、资源或协议前提。没有充分证据时保持INCONCLUSIVE；不能将更多运行数量、一个成功诊断或更复杂Runtime本身作为进入G5的理由。

本Markdown是交接入口，不替代逐run原始日志。新实验应另建检查点、冻结设计、保留失败与未执行分母，并在结束后再次保存实际环境与源码身份。

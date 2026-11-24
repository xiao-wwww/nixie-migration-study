# Nixie checkpoint 证据阅读与校验指南

本 checkpoint 保留七份既有原档，并另附有限的关键阅读集。原档内容没有重写；关键阅读集复制整份文件，不截取日志片段。新核验记录不替代历史实验结论，也不把未封存的早期文件追溯描述为当时已经封存。

## 先读什么

1. 先读 `reports/Nixie_Work_Checkpoint_20261024.md` 与 Word 人类阅读报告，确定阶段、版本和结论边界。
2. 用 `metadata/archive-inventory.json` 定位完整旧包、预期哈希来源、内部根目录和本次 SHA256/CRC 结果。
3. 用 `metadata/key-evidence-manifest.json` 检索已经展开的 `evidence/key/` 文件。每项记录原路径、复制路径、字节数、SHA256 与选择理由。
4. 需要重算结果、审阅未展开的大日志或重建源码时，使用完整原档。关键阅读集不能替代完整数据集。

各报告中的实验时间均遵循 Asia/Shanghai。历史 PID、当前状态文件和旧命令只记录对应时点；新的接续工作必须重新核对机器、进程和文件身份。

## 完整原档

总包的 `evidence/archives/` 内保存以下七份 ZIP 原字节以及五份既有外置 seal/manifest。七档合计 **975,669,296 字节**。本次逐档 SHA256 读取和 ZIP CRC 检查均通过；原文件的大小及修改时间在检查前后保持不变。

| 原档文件名 | 覆盖阶段 | ZIP 内部入口 | 历史哈希来源 |
|---|---|---|---|
| `nixie-concurrent-20261023-012537.zip` | 最初双进程注册与 1024×1024 算术复现 | `20261023-012537/` | 未发现历史外置 seal；本 checkpoint 首次建立当前 SHA/CRC 收据 |
| `nixie-research-20261023-evidence.zip` | 诊断四方向迁移与初始实验基础 | `nixie-research-20261023/` | 后续 auto-residency README 引用的历史 SHA256 |
| `nixie-auto-residency-20261023-evidence.zip` | 自动驻留预算及 Research A B | 根目录 `README.md` 与 `reports/` | 同名 `.manifest.json` |
| `nixie-hybrid-20261023-evidence.zip` | Research C 受控 Hybrid v1 v2 v3 | `hybrid-20261023/` | `nixie-hybrid-20261023-seal.json` |
| `nixie-gap-study-20261024-checkpoint2-evidence.zip` | 旧收益归因 文献审计 服务器历史 checkpoint | 根目录 `README.md` 与 `00_inventory.md` 等 | 对应 checkpoint2 seal |
| `nixie-cublas-20261024-evidence.zip` | 六入口 cuBLAS 修复 真实应用与完整状态回收 | 根目录 `README.md` 与 `real-app-runs/` | 对应 cuBLAS seal |
| `nixie-wsl-completion-20261024-evidence.zip` | 退出修复 容量对照 设备采集 混合优先级归因 | `nixie-wsl-completion-20261024/` | 对应 WSL completion seal |

不要给所有旧 ZIP 假定相同目录前缀。比如最后一包的实际成员为 `nixie-wsl-completion-20261024/README.md`，而 cuBLAS 包的实际成员就是 `README.md`。全部成员计数与根目录枚举保存在 `archive-inventory.json`，无需靠文件名猜测。

本 checkpoint 的工作目录为避免重复占用约 976MB，不再次复制七份旧 ZIP；它们在新总 ZIP 中按上述 `evidence/archives/` 路径直接嵌入。本地工作目录下可使用 inventory 中的 `source_absolute` 访问原档。解压最终总包后，使用 `archive_member` 指定的相对路径。

## 关键阅读集

`evidence/key/<原 artifact 目录名>/<原相对路径>` 保留原目录结构，共 **613 个文件、83,724,693 字节**，小于 80MiB。选择依据如下。

- 每阶段的主报告、主要数值表和解释边界先于案例日志。
- 最后阶段的全部根级 JSON、完整证据索引、16组明确分组设计与聚合、分母表、最终科学图和31文件源码快照优先纳入。
- 新监测各 cohort 的冻结顺序、summary、completion 与实际 error log 保留，以便区分计划量、尝试量和未执行量。
- 原始应用 PASS、独立校验 INCONCLUSIVE、启动前拒绝、运行中安全 FAIL、修复后 PASS 均有代表性记录；不只选择成功轮次。
- 包含同优先级 Hybrid `054643-288046` 的完整 LLM 原始日志、两个训练日志、daemon 记录、结果、48条外生到达和独立检查。该轮只是归因诊断，不进入正式性能均值。
- 包含 Native `051047-959994` 的真实启动前安全拒绝记录，避免把拒绝误读为实际 OOM。

有十二项候选文件没有再次展开到阅读集，包括大 daemon 日志、另外三轮较大 LLM 日志、最终二进制和一份历史迁移明细 CSV。它们仍完整保留在相应原档；`key-evidence-manifest.json` 的 `larger_or_budget_omitted_from_reading_set` 记录其原相对路径、字节数和原因。没有用删行或截断来把文件塞进阅读集。

## 代表性记录如何使用

下列相对路径均位于关键阅读集的 `nixie-wsl-completion-20261024/` 下，未展开的大文件按上一节返回完整原档查阅。

| 记录 | 阅读目的 | 不能改写的状态 |
|---|---|---|
| `mixed-capacity-runs/20261024-054643-288046-hybrid-w10240-s20-n2/` | 同优先级 Hybrid 的结果、状态寿命及9个实际服务请求交集 | 独立单例诊断 PASS；整组伙伴失败，不能进入正式性能比较 |
| `mixed-capacity-runs/20261024-054759-914332-temporal-w10240-s20-n2/` | 1,563,041,792B RAM 低于固定门限后的真实中止与退出码 | 应用及独立校验 FAIL；后端顺序 PASS 不改变应用 FAIL |
| `mixed-capacity-runs/20261024-053707-124986-hybrid-w10240-s20-n2/` | 48请求、20MiB内存/yield等待约41.337秒、前台先退出 | source PASS；共同状态窗口 INCONCLUSIVE |
| `mixed-capacity-runs/20261024-052829-705276-hybrid-w10240-s20-n2/` | 原24请求观察窗口不足 | source PASS；共同状态窗口 INCONCLUSIVE |
| `capacity-runs/20261024-040544-476320-quantum-tuning-w10240-s20-n2/` | 自然触发的已提交 D2H 关闭错误与 OS-dead 取消 | 原独立 FAIL 和明确命名的 v2 修正报告并存；取消不算复制成功 |
| `capacity-runs/20261024-035903-841338-hybrid-terminal-d2h-gate-w12288-s20-n2/` | W12288 双训练、真实状态和分层迁移可行性 | 正确性通过，不自动构成物理整卡容量收益 |
| `capacity-runs/20261024-050624-980341-direct-monitor-gate-w12288-s41-n2/` | 新监测高点读数过期的原始失败 | source FAIL，不能用事后正常采样覆盖失败 |
| `capacity-runs/20261024-051529-822661-hybrid-tuned-w10240-s45-n2/` | 最新同版本容量成功点与完整进度 | 仅属于预声明容量组；不能拿最快单例替代全部组 |

入口文件优先顺序为 `metadata.json`、`results.json`、明确选择的 `independent-*.json`、`backend-order-gate.json` 和 `monitor-identity.json`，然后再读原始任务与 daemon 日志。原 source 结论和独立报告是不同层次，不能只提取一个 PASS 字符串来决定整轮是否合格。

## 哈希与复核约定

SHA256用于检测文件字节是否一致，不是安全正确性的证明。CRC用于检查 ZIP 成员的完整性，不替代数值、协议或统计检查。当前 checkpoint 的 archive inventory 区分了历史封存声明、本次实际核验与缺少历史哈希的情况。

若仅核对一个原档，可在 Windows 使用 `Get-FileHash -Algorithm SHA256 -LiteralPath <原档路径>`，再与 inventory 中对应条目比较。接续者应先核对档案与源码身份，再建立新的实验目录和冻结设计；不要在这些旧档案里补日志、改状态或覆盖失败。

最终总包的文件级清单及外置校验收据由 checkpoint 打包步骤生成。该外层收据只陈述本次报告和原档集合的打包完整性，不将历史已知失败升级为 PASS。

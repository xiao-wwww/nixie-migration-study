# Nixie 检查点交付包

日期：2026-10-24，Asia/Shanghai。本检查点汇总已封存实验，不新增 GPU 实验，不修改仓库、驱动、系统依赖、项目同步文件或历史归档。

## 两份报告

- [Work 接续报告 Markdown](reports/Nixie_Work_Checkpoint_20261024.md)：19 节，覆盖环境与版本、全部研究阶段、真实结果及失败分母、路径陷阱、证据入口、接续顺序和停止条件。
- [人类阅读报告 Word](reports/Nixie_研究进展_Checkpoint_20261024.docx)：11 页，含关键结果表、容量图与混合负载时间线，解释进展及研究含义。最终版本已经实际渲染并逐页检查。

当前结论仍为 **G4 INCONCLUSIVE，G5 尚未进入**。受支持路径的正确性、实际迁移和退出处理已有证据；物理显存容量收益、稳定混合应用收益和跨进程 SM 同时执行仍未充分证实。没有新增 RTX 5090 服务器实验，历史 checkpoint1 与本地实测明确区分。

## 证据在哪里

- [证据阅读指南](evidence/EVIDENCE_GUIDE.md)说明结论如何追溯到实际运行。
- `evidence/key/`：613 份整文件关键阅读集，83,724,693 字节。包括汇总、CSV/JSON、科学图、成功与失败日志、退出码、daemon 记录、版本和源码快照等；没有为缩小文件而截断日志。
- `evidence/archives/`：总 ZIP 内原样嵌入 7 个历史 ZIP 和 5 份既有外置 seal/manifest，保存完整证据。7 个 ZIP 原始总大小 975,669,296 字节；内部字节未重写，外层使用 ZIP_STORED 保存这些归档。
- [归档库存](metadata/archive-inventory.json)记录旧包路径、大小、SHA256、内部目录与历史哈希来源。
- [关键证据清单](metadata/key-evidence-manifest.json)记录选入依据、源路径及每份文件 SHA256。12 项未重复展开的大文件仍在完整旧包中。
- `qa/` 保留报告事实核对、证据独立校验和最终排版检查收据。内部 Word 渲染 PDF 与 PNG 只用于质检，不作为交付内容；原实验的科学图仍保留。
- `build/` 保存本次报告与封装脚本。它们用于审查生成过程，不应在封存目录中直接重跑。

本地工作目录为避免冗余，不复制约 976MB 的 7 个原档；可按库存的 `source_absolute` 读取。解压本总包之后，原档实际位于 `archive_member` 指向的 `evidence/archives/` 下。

**每个旧 ZIP 应解压到各自独立目录。** cuBLAS、auto-residency、gap-study 等旧包没有统一的顶层文件夹；把所有旧包平铺解压到一起会覆盖同名 README。报告中原 Windows/WSL 绝对路径代表历史机器布局，换机器接续时需映射，不能假称已有连接。

## 完整性核验

外层 `CHECKPOINT_MANIFEST.json` 列出本总包所有其它成员的路径、大小、SHA256。它不列自身；外置 `nixie-checkpoint-20261024-seal.json` 另行固定整个总 ZIP 的 SHA256、manifest 哈希、成员数量和实际检查结果，避免自引用。

封装时逐成员读取检查 SHA256 和 ZIP CRC，并核对成员集合及无重名；再次确认旧档与原库存字节一致。哈希只能证明字节完整性，不能替代科学或正确性验证。

若需要独立复查，可在解压后的新目录使用 Python 3 标准库脚本，只读取总 ZIP：

```text
python build/verify_checkpoint.py /path/to/nixie-checkpoint-20261024-package.zip
```

PowerShell 可用 `Get-FileHash -Algorithm SHA256` 对总 ZIP 计算哈希，与外置 seal 比较。不要使用旧 PID 清理进程，不要把旧的 `final_state` 或实验运行脚本重放进封存目录。后续实验应新建目录、版本与清单。

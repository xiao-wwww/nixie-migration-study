# Nixie 显存迁移研究

[English](README.md)

本仓库汇总 2026 年 10 月和 11 月的 Nixie GPU 显存迁移与调度实验，收录源码快照、实验和审计脚本、配置记录、结果、报告与工作目录存档。

## 仓库目录

| 目录 | 内容 |
| --- | --- |
| [`source/`](source/) | 运行时源码快照、补丁和原生测试代码。 |
| [`scripts/`](scripts/) | 实验启动脚本、分析脚本和独立检查程序。 |
| [`configurations/`](configurations/) | 实验设计、清单、构建设置和环境记录。 |
| [`results/`](results/) | 便于查阅的结果表、汇总和审计输出。 |
| [`reports/`](reports/) | 实验笔记、检查点报告和图表。 |
| [`archives/sealed/`](archives/sealed/) | 原始 ZIP 证据包及已有的校验记录。 |
| [`archives/snapshots/`](archives/snapshots/) | 按研究批次归档的工作目录快照，包含原始运行记录并保留目录结构。 |

各类浏览目录沿用原始研究批次名称和文件相对路径。需要打开原始笔记里的相对链接，或按照对应批次的说明复跑时，请先解压该批次的工作目录快照。

## 研究批次索引

| 批次 | 内容 |
| --- | --- |
| `nixie-concurrent-20261023` | 双进程实验脚本和早期并发运行记录。 |
| `nixie-research-20261023` | 初始实验执行包、迁移诊断和基线记录。 |
| `nixie-hybrid-20261023` | 受控混合调度试验、分组准入和迁移记录。 |
| `nixie-auto-residency-20261023` | 自动驻留预算和成本感知调度实验。 |
| `nixie-gap-study-20261023` | 研究缺口评估、负载支持情况和 WSL 检查点 2 证据。 |
| `nixie-cublas-20261024` | cuBLAS 覆盖情况及应用状态迁移与恢复验证。 |
| `nixie-wsl-completion-20261024` | WSL 运行时修复、容量测试和设备执行证据。 |
| `nixie-checkpoint-20261024` | 10 月证据汇总和[检查点报告](reports/nixie-checkpoint-20261024/reports/)。 |
| `nixie-e0-20261118` | 环境检查、E1 运行记录和 E2 显存压力预实验。 |
| `nixie-e2e4-20261118` | E2 压力实验、E3 证据来源核查和 E4 暂停策略对照。 |
| `nixie-e5-20261118` | E5 校准、分组运行和审计记录。 |

## 获取工作目录快照

ZIP 证据包和工作目录存档分卷使用 Git LFS。安装 Git LFS 和 7-Zip 后，可以按批次下载所需文件。下面的命令用于下载并解压 E2–E4 快照。

```sh
git lfs pull --include="archives/snapshots/nixie-e2e4-20261118.7z.*"
7z x archives/snapshots/nixie-e2e4-20261118.7z.001
```

把同一批次的所有分卷放在同一个目录，打开 `.001` 分卷开始解压。E5 使用 gzip 压缩的 tar 存档。在支持硬链接的文件系统上执行 `tar -xzf archives/snapshots/nixie-e5-20261118.tar.gz` 解压。存档只保存一份字节完全相同的二进制数据，同时保留每个原始文件路径。

[`archives/manifest.csv`](archives/manifest.csv) 列出存档文件及其 SHA-256 哈希。快照保留原始实验目录结构，过滤 Git 元数据、本地环境文件、构建缓存和 Python 缓存。原始封存包按原字节保存。

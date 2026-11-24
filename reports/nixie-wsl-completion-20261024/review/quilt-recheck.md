# Quilt 原始来源补查

本次继承旧审计，仅补 Quilt；未重新审读其他七篇。2026-10-24 的结论：**期刊全文仍未取得；取得同题作者博士论文，机制证据可分版本补充，不能冒充期刊原文。**

| 来源 | 获取结果与身份 |
|---|---|
| [作者实验室出版物页](https://corelab.or.kr/Pubs/) | 列出 Quilt 期刊文献及作者、JSA 173:103696、April 2026；另列 Jaeho Lee 同题博士论文 August 2026。 |
| [作者提供的 Quilt 摘要](https://corelab.or.kr/Pubs/index.php?abs=1&setselect=jsa26_quilt) | 原始作者摘要可读，仅用作题名/机制概要交叉检查。 |
| [期刊页面](https://www.sciencedirect.com/science/article/pii/S1383762126000147) | 本次 HTTP 403；`reference/quilt-recheck/publisher-fetch.json` 保存时间、URL、状态；没有期刊 PDF，不声称全文审计完成。 |
| [同题作者博士论文 PDF](https://corelab.or.kr/Pubs/phdthesis_jaeho.pdf) | 170 页，正文系统名为 **PAGRUS**；本次取得全文，版本与 Quilt 关系未被原文逐一证明。保存 PDF/text/hash；SHA256 `1cc1bf33c33b098143e634118bbe95d154184d79597e32949af60276c558c153`。 |

以下仅归属同题论文的 PAGRUS 版本：

| 原始章节（正文页；PDF 从 1 计页） | 已核验机制 | 对当前研究缺口的约束 |
|---|---|---|
| §4.4.2（64–65；81–82） | 跨任务共享张量在 GPU 池保留至最后消费者；任务内池由编译期存活分析规划。 | 已覆盖语义可见张量的生命周期，不宜声称既有工作均不处理跨阶段状态。 |
| §4.5（65–69；82–86） | ISSUE/TASK_DONE 及共享池事件连接编译器与调度器。 | 是编译器协作接口；不能外推为任意 CUDA 提交线程的停止、同步、DMA 安全协议。 |
| §5.2.1–5.2.2（74–79；91–96） | 按已准入任务剩余峰值与候选峰值做保守准入；压力时推迟新租户，避免反应式驱逐，保留共享 GPU 池。 | 容量准入/排队已是必要公平基线，不能只对比无控制并发 OOM。 |
| §6.6.1（106–108；123–125） | 扩展涉及逐级 KV 池及前缀复制，并区分首步与稳态解码。 | 不能把相关工作概括为只支持静态单次推理；这不等于证明 Nixie 的不透明状态迁移正确。 |

未取得本版本的可运行代码，也未核验其与期刊实现完全一致。Quilt 期刊的暂停/恢复安全细节仍标记 UNKNOWN，不以摘要空白作为机制不存在的证据。当前 Nixie 应以全状态数值、覆盖区间、迁移与同步协议证据建立差异；本次阅读本身不构成新颖性证明。

完整来源清单见 `reference/quilt-recheck/files-manifest.json`；原有文献矩阵保持只读。

## B2 原始仓库基线的独立状态

`baseline-original/build.log` 记录原始 HEAD 在当前 Rust/WSL 的构建失败：variadic `open` 的导出定义为固定参数，与标准运行时符号 ABI 不匹配，触发 `invalid_runtime_symbol_definitions`。未修改该 checkout，未将已加入 cuBLAS/同步/调度修复的当前二进制冒充 upstream。若后续做最小 ABI/NVML 移植，应单独命名 B2-port、保留 diff 与二进制 hash；原始 B2 仍记录 portability FAIL。

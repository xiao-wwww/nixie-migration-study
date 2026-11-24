# G2：相关工作机制审计

状态：**7 项全文机制章节已读，Quilt 为 PARTIAL**。这是来源审计，不是本地复现；具体版本、平台、SLO、代码与缺失项见两份完整矩阵。

| 工作 | 已覆盖的设计范围 | 本候选问题仍需验证的边界 |
|---|---|---|
| Nixie | 透明 temporal、分层迁移；§8 讨论 co-location / policy extensibility | 对非 victim 的回收干扰是否超出简单调参/选择性暂停 |
| Valve | selected handles、通道暂停、quarantine 与框架恢复 | 其 KV/请求失效与重算语义不同于通用无损 opaque-state 路径 |
| MOLT | 在途 slot 保护、operator snapshot、训练进度保留、activation 重算 | 不能把在途保护或保留进度单独称为新贡献 |
| BLESS | 自适应 spatial/temporal、kernel squad、部署容量检查 | 显存超售/无损回收协议尚未由所读章节建立 |
| LithOS | 透明 driver interposition、TPC quota、atomization | 论文容量 contention 不在已评估范围；不等于一般不支持 |
| Prism v3 | 模型/KV 语义、elastic pool、预热 engine、迁移与容量调整 | 不能误写为每次恢复都从零重启；通用 DMA 协议细节 UNKNOWN |
| TGS | 透明 managed-memory、优先放置、提交限流 | 透明保状态超售已是强相关工作，必须作为基线范围考虑 |
| Quilt | ONNX / compiler、peak-memory 分区与调度 | 出版社 403，全文机制与状态恢复细节仍 UNKNOWN |

来源、原文节号、平台和 artifact：

- [Nixie / Valve / MOLT 完整审计](literature/closest-three.md)，对应 [BibTeX](literature/closest-three.bib)。
- [BLESS / LithOS / Prism / TGS / Quilt 完整审计](literature/adjacent-five.md)，对应 [BibTeX](literature/adjacent-five.bib)。
- 来源下载哈希见 `literature/closest-source-manifest.json` 和 `literature/adjacent-sources/audit-manifest.json`。

当前代码层审计显示，Prism 当前公开 artifact 要求 PyTorch ≥2.10，本机 2.9.1 不满足该 artifact 条件；这不是论文统一的最低要求。MOLT 中 pinned pool 指 GPU 常驻池，不能等同 CPU pinned/SHM。

研究推论：需要证明真实压力下，对独立应用 B 的无损回收使仍驻留 A 产生哪一项无法被强简单基线消除的损失。现有文献与当前小规模结果都不足以确认该缺口成立；不能直接用“透明＋Hybrid＋在途保护”包装创新。

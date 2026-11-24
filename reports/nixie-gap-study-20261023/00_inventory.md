# G0：版本、环境与证据

状态：**PASS_WITH_DISCLOSED_MIRROR_CONFLICT**。环境初始盘点见 [environment.json](environment.json)，结束状态另存 [final-state/state.json](final-state/state.json)，不混用时间戳。

实际访问：Windows 本机 + Ubuntu-22.04 WSL，用户 biubiu，`/home/biubiu/Nixie`；RTX 5060 Laptop 8151 MiB，UUID `GPU-0f63e836-56e0-8291-5916-408b84e513b7`。服务器仅读取项目聊天证据，没有远程登录或 GPU 操作。

HEAD 为 `eebf5839a869041e8ee2f342775b4b3041ab2fd0`。23 个 tracked 修改、2 个新增 Rust 源文件属于先前 v3；本轮没有修改。结束时 diff、新增文件与两个 release binary 哈希均匹配 v3。可重建差异和 25 个源码文件已保存到 `source-final/`，既有成功构建证据保留在 `build-manifest.json`。本轮无源码变化，未重复构建或重复旧测试计数。

| 文件 | SHA256 |
|---|---|
| nixie | ae099ed0e4bf8882e7671745ffd2605912c66a27be8cd947366296068d287474 |
| libnixiesidecar.so | 7a57646f79ab65fba8c7996fa46d9b2c33c5c43a80139ef697bc3b5daf51f3bd |

独立审计对旧 ZIP/canonical 封存的 4128 项逐一核验，全部匹配。旧 Windows 展开镜像有 80 项缺失或陈旧，保留冲突、没有补改原件。引用以对应封存包/canonical 为准；详情见 [证据审计](inventory/evidence-audit.md)、[机器审计](inventory/verified-evidence.json)、[证据索引](inventory/evidence_index.csv)。

旧 35 轮常规工作负载为 33 PASS / 2 FAIL；v3 子集为 25 PASS / 0 FAIL。两次失败保留。负例、profiling、CUPTI 诊断独立计数，不混入性能通过轮数。重新解析确认 v3 的全量数据校验、2652 次正字节复制、690 次全组 Stop；这是有限覆盖下的协议证据，不是通用形式化安全证明。

旧虚拟环境保持原样。新隔离环境位于 `apps/venv`，只读复用原 torch 安装，单独安装 NumPy 2.2.6、Matplotlib 3.10.7、Transformers 4.57.1 等二进制轮包；完整 freeze 和 wheel 哈希见 `apps/setup/`。未改驱动、系统依赖或机器级网络配置。WSL DNS 失败后通过 Windows HTTPS 下载公开资产，哈希复核后复制入 WSL。

论文评价推荐版本 `b7466db682cecc0b8a566e814701191d466a0a93` 的 Git 对象可访问，但尚未作为 B2 构建/运行。不得用当前带修改的 temporal 对照冒充论文原始版本。

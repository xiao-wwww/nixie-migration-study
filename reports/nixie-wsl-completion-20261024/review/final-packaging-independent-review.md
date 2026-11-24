# 最终环境与证据封存独立审查

审查对象为 `scripts/final_state.py`、`scripts/seal_completion.py` 及其调用的 launcher 读写函数。此次只读审查，没有执行最终环境检查、打包或封存，也没有修改这两个脚本。结论：在所有实验结束、输入冻结、仅 root 执行最终封存的既定前提下，先前发现的实质缺口均已修复，当前没有新的阻塞意见。真正的环境 PASS、归档 SHA256 和 ZIP 成员验证结果必须由 root 的最终执行产生，本文不能替代它们。

## 已复核的修复

| 原缺口 | 修复后的要求 |
| --- | --- |
| 只核对磁盘二进制，修改源代码后可能未重建 | 当前 tracked diff SHA256、untracked Rust 文件完整集合及哈希、31 个 source snapshot 文件、snapshot/build manifest、Git HEAD 和二进制全部一致 |
| 普通 daemon 可能仍运行旧映像 | `/proc/<pid>/exe` 的 SHA256 等于已测试 release，argv 指向当前仓库 |
| 普通配置清单缺少故障注入和库路径门 | 拒绝 `NIXIE_HYBRID_TEST_FAIL_SYNC` 等实验开关，验证 `LD_LIBRARY_PATH=/usr/lib/wsl/lib` 及原 daemon 参数 |
| canonical 异内容文件直接覆盖镜像证据 | 覆盖前保留镜像原字节于独立目录，记录双方 SHA256、原路径和保留路径；禁止覆盖已有保留版本 |
| canonical 的 scripts 普通文件与镜像 scripts 目录碰撞 | 显式映射为 `packaging-preserved-canonical/scripts.raw-file`，保留原始字节及映射哈希，不改 canonical 原件，不覆盖可执行脚本目录 |
| ZIP 内 manifest 仅 CRC、seal 引用磁盘版本 | 固定 manifest SHA256，验证 ZIP 内 manifest 相同，完整成员集合和数量正确，每个内容成员 SHA256 正确，最后检查磁盘 manifest 未变 |
| 末尾写 seal 可覆盖后出现的同名文件 | ZIP 和 seal 都采用独占创建，旧归档及 seal 已存在时拒绝；旧 cublas 归档须符合既有固定 SHA256 |

launcher 的 `command` 默认在非零退出或超时抛错，因此 final_state 中保存检查日志并不等于忽略命令失败。源/build 绑定利用已有成功构建快照，没有改写历史构建记录。普通 daemon 保持运行是明确的最终状态，不误称为所有 Nixie 进程退出。

## 覆盖范围及边界

封存以 canonical 与 Windows 镜像的文件并集为基础，仅排除 Python 字节码缓存及原始 baseline 的 Cargo target 缓存，排除清单保留路径与大小。原成功、失败、中止及独立重判材料均由实际文件进入清单，不因结果标签筛除。镜像独有的脚本/报告会进入 ZIP。

只读实查了 review/analysis 下小于 2 MB 的同名文件，发现异字节冲突 0。这不是全树冲突总数。可选全树元数据枚举会深入庞大的 baseline target，已停止该枚举，未把不完整结果当作全树结论。最终完整文件数、排除数、冲突保留数应使用正式 seal 生成的 manifest 和 packaging-exclusions。

final_state 的自动空闲检查针对 Nixie 注册客户端；原生任务、外层控制器与新文档写入是否全部结束，仍由 root 的串行实验收尾与输入冻结保证。归档是该冻结时点的证据快照，不承诺收录之后普通 daemon 新产生的日志。出现输入变化、已存在 seal、冲突保留路径已存在或哈希不符，应保留失败现场并停止，不能覆盖旧包来继续。

最后一行加固已落实并只读复核：canonical 复制后验证目标哈希仍等于复制前取得的 canonical_hash，复制期间输入变化或复制异常导致不一致时立即拒绝封存。本审查不要求扩大实验或另行安装依赖。

审查时文件 SHA256：

- final_state.py：`d8b12b2625ed740f9a74c41b836a6abdedf69eeb6b228d089a7a7aebc5f11cad`
- seal_completion.py：`8681f2ae09a70faabe79f88a5ac4997193793ee8975571c6a7df2e5d42e4abf4`

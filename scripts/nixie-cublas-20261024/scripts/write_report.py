"""Generate the report only from completed, separately validated records."""
import json,shutil,hashlib,subprocess,sys
from pathlib import Path
import launcher as h

analysis=h.ROOT/'analysis';s=json.loads((analysis/'summary.json').read_text());rows=json.loads((analysis/'application-runs.json').read_text())
states=[x for x in rows if x['cohort']=='state-eviction' and x['status']=='PASS']
assert len(states)==5 and all(x['storage_status']=='PASS' and x['comparison']=='PASS' for x in states)
assert len([x for x in rows if x['status']=='FAIL'])==1
probes=json.loads((analysis/'probes.json').read_text());assert sum(x['status']=='FAIL' for x in probes)==1
assert all(x['validation']=='PASS' for x in probes if x['status']=='PASS')
build=json.loads((h.ROOT/'build-manifest.json').read_text());count=s['counts']
full=[x for x in rows if x['steps']==4096 and x['status']=='PASS']
minacc=min(x['accuracy'] for x in full)
state_copies=sum(x['migration_operations'] for x in states)
state_attributed=sum(x['state_attributed_operations'] for x in states)
maxproc=max(x['registered_peak'] for x in rows)
exceptions=sum(x['post_completion_os_death_exceptions'] for x in rows if x['status']=='PASS')
f=h.ROOT/'final-state'
h.command(f,'cpu-evidence-tests-final',[sys.executable,'-m','unittest','discover','-s',str(h.SCRIPTS),'-p','test_*.py','-v'],timeout=60)
h.mirror(f)
reference=h.MIRROR/'reference';reference.mkdir(exist_ok=True)
plan=Path('/mnt/d/wsy/Documents/PAPERS/Nixie/new_Astra_ver/Nixie_Work_研究缺口与可行性验证执行书.md')
shutil.copy2(plan,reference/'guiding-plan.md')
prior=h.MIRROR.parent/'nixie-gap-study-20261023'
server_prior=prior/'server-checkpoint1/README.md'
(reference/'server-checkpoint1-prior-summary.md').write_text('服务器 checkpoint1 接续\n\n来源为此前封存阶段读取的项目聊天 [服务器checkpoint1](chatgpt-conversation://6adb90c7-d2c8-83ee-a070-eeef49787c85) 用户粘贴记录。本轮只复核此前摘要，没有建立服务器连接，也没有新增服务器实验。\n\nRTX5090 的 Native+MPS 小探针中，两类kernel各六条，设备活动区间重叠并集82447876ns、任一kernel活动并集82450084ns，约99.9973%。此比例仅适用于该探针区间，不代表整段程序或SM利用率。原始nsys文件、探针源码及PID/correlation映射仍未取得；MPS+Nixie未验证。WSL的新正确性结果不能据此升级为设备并发或MPS兼容证据。\n\n原摘要与聊天导出位于上一阶段server-checkpoint1目录；其封存收据复制为previous-phase-seal.json，原文件路径和摘要SHA256见origins.json。')
shutil.copy2(h.MIRROR.parent/'nixie-gap-study-20261024-checkpoint2-seal.json',reference/'previous-phase-seal.json')
h.save_json(reference/'origins.json',dict(plan_original=str(plan),plan_sha256=hashlib.sha256(plan.read_bytes()).hexdigest(),
    server_context_source='Prior sealed checkpoint2/server-checkpoint1; no new remote access or server experiment',
    prior_server_summary=str(server_prior),prior_server_summary_sha256=hashlib.sha256(server_prior.read_bytes()).hexdigest(),
    prior_evidence_root=str(prior)))
report=f'''Nixie WSL cuBLAS 覆盖与真实应用正确性：2026-10-24
================================================

本轮已完成用户要求的有界 cuBLAS 拦截修复与真实应用正确性验证。**五轮完整状态回收/恢复实验通过**，其中包括三个种子、max_active=1 对照及一次 checkpoint 恢复。所有结论限于本页列出的应用与配置；计划书 G4 的整体研究判断仍为 **INCONCLUSIVE**。

执行环境为用户现有 Windows / WSL2 Ubuntu 22.04、RTX 5060 Laptop 7.96 GiB、PyTorch 2.9.1+cu128、cuBLAS 12.8.4.1。实际操作仓库 `/home/biubiu/Nixie`；未修改驱动、安装系统依赖或连接服务器。此前封存目录和项目 `sources/` 保持只读。本轮目录独立，WSL 原件在 `/home/biubiu/nixie-experiments/cublas-20261024`。

| 独立实验组 | 真实结果 | 可以支持的结论 |
|---|---|---|
| 原生真实应用对照 | 4/4 PASS，含1轮512步冒烟与3轮4096步正式对照 | 同输入、同单线程autograd配置的数值基准 |
| Nixie全部驻留 | 4/4 PASS，managed预算512MiB | cuBLAS调用覆盖及两真实应用结果一致 |
| managed预算112MiB | 9/9应用/协议PASS，含3轮checkpoint | 两应用发生双向复制；9轮均未命中记录的模型/Adam存储，状态归因INCONCLUSIVE |
| 100MiB预算＋固定100MiB占位任务 | 5轮PASS；另保留首次严格检查FAIL | 5轮都证明记录的模型/Adam存储完整双向搬移并保持数值正确 |
| 拒绝测试 | 6/6符合预期 | 未启用、设备标量、第二线程、捕获、Graph、非primary context受到相应门禁 |
| 兼容/协议回归 | 普通模式GEMM、双任务算术、三任务迁移全部PASS | 已验证范围内未破坏原基线行为 |

正式真实负载为固定revision的 Pythia-14M FP32 eager推理，每轮24请求、每请求16 token；MNIST MLP 784→256→128→10，Adam、batch128、4096步。Native与Nixie使用相同seed、确定性配置、关闭TF32，并显式设置 `torch.autograd.set_multithreading_enabled(False)`。因此这是经过配置的应用支持验证，不是任意训练程序无需调整即可透明运行的证明。

每轮比较全部token、每个token完整logits的SHA256、全部4096个loss、完整模型与Adam状态hash以及准确率，均逐项相等。正式轮次最低准确率为 **{minacc:.2%}**。checkpoint包含模型、优化器和CPU/CUDA RNG，重建对象后校验状态，再继续至相同最终结果。全部计时均属于插桩正确性实验，不用于宣称性能优势。

完整状态实验的每一轮，LLM的76个参数、训练的6个参数和12个CUDA Adam状态都在有效存储生命周期内获得完整GPU→SHM及SHM→GPU覆盖；地址、allocation generation、迁移开始/完成与存储manifest逐项关联。五轮共有 **{state_copies}** 次配对成功的GPU↔SHM复制，其中 **{state_attributed}** 次与记录的真实状态相交。核验不把不同生命周期的片段拼接，也不把workspace搬移算作模型状态搬移；尚未逐存储证明KV cache、梯度、其他buffer或CPU optimizer状态的迁移。

本轮观察到的注册进程数最高为 **{maxproc}**；全部真实应用PASS轮次共核验 **{sum(s['real_app_observed_symbols'].values()):,}** 次cuBLAS调用。没有发现成功quiesce ACK落在尚未退出的cuBLAS host调用区间内。最小采样物理空闲显存为 **{s['physical_gpu_min_free_bytes']/1024**3:.2f} GiB**，所以这些受控预算实验不代表真实物理容量压力，也不证明设备kernel重叠。

源码修复为六个LP64入口的typed wrapper：`cublasSgemm_v2`、`cublasSgemmEx`、`cublasSgemmStridedBatched`、`cublasGemmEx`、`cublasGemmStridedBatchedEx`、`cublasLtMatmul`。外层持有现有submission许可；库调用返回后，暂停流程继续依赖primary-context同步排空GPU工作。四个入口经PyTorch小矩阵实测，SGEMMEx/Lt另有逐元素直接调用验证；真实应用实际使用其中SGEMM、strided-batched与Lt路径。[ABI与同步审计](review/abi-audit.md)

首次探针证明PyTorch已绑定sidecar，但 `RTLD_NEXT` 找不到局部加载的原cuBLAS，返回NOT_INITIALIZED。修复只在已加载的固定SONAME上执行 `RTLD_NOLOAD` 查找，校验真实DSO路径并保留handle，不全局拦截dlsym或cuGetProcAddress。失败探针及两次构建日志都保留。[解析回退审计](review/resolver-fallback-audit.md)

实验开关仍需显式启用：受控scheduler/residency与 `NIXIE_HYBRID_MAX_ACTIVE=1/2`、`NIXIE_CUBLAS_COVERAGE=1`。Hybrid支持边界为一个可见GPU、device0 primary context、单host提交线程和已核验的eager GEMM配置。普通模式透传。其它cuBLAS族、`_64`、静态/显式DSO调用、任意Driver API、cuDNN、NCCL等仍可能绕过，不能把六入口支持写成全CUDA覆盖；BF16等候选类型也没有真实模型正确性结论。

首个100MiB完整回收轮的三任务退出码均为0，数值、完整状态归因与协议均PASS，但严格调用核验因应用完成后的一个quiesce失败标为FAIL，原 `results.json` 保持FAIL。独立复核确认后续只有OS确认死亡路径，未有该PID的新提交/许可/迁移；另存 `PASS_WITH_PROVEN_POST_COMPLETION_OS_DEATH` 报告。失败同步仍为false，绝不算作成功ACK或迁移许可；具体CUDA错误码未记录，不能断言驱动根因。后续五轮中使用该严格限定例外的次数为 **{exceptions}**。[完整退出取证与反例规则](review/post-completion-quiesce-forensics.md)

Release构建、51项相关Rust单元测试与最终74项CPU证据测试通过。原默认模式与迁移回归通过，交付前再次核对源码/二进制hash、共享内存及空注册表，并恢复普通daemon（128m SHM、256m hostmem、g:0.5、auto-prefetch=false，实验开关关闭）。

构建源HEAD为 `eebf5839a869041e8ee2f342775b4b3041ab2fd0`，保留用户既有dirty改动。完整diff SHA256为 `{build['source_diff_sha256']}`；新sidecar SHA256为 `{build['binary_sha256']['libnixiesidecar.so']}`。未跟踪源码也单独保存与校验，不能仅依靠git diff重建。[源码与构建清单](source-final/build-manifest.json)；[完整diff](source-final/git-diff.log)；[文件快照](source-final/files/src/sidecar/src/intercept_cublas.rs)

服务器checkpoint1仍单独处理：此前用户粘贴的RTX5090 Native+MPS探针出现设备区间重叠；本轮未获得原始nsys文件、未连接服务器，也未验证MPS+Nixie。它不能替代WSL的设备trace。本轮补齐的是计划书G2的应用支持前提；G3真实容量曲线、强基线和G4贡献判断仍待后续证据，未扩展实现新的调度机制。[原计划](reference/guiding-plan.md)；[服务器接续摘要](reference/server-checkpoint1-prior-summary.md)

复查入口：[逐轮表](analysis/application-runs.csv)、[统计JSON](analysis/summary.json)、[探针与失败索引](analysis/probes.json)。每个run保留完整任务日志、退出码、daemon trace/stdout、原始status采样、输入设计、数值比较及协议报告。`analysis/*-storage.json` 与 `*-calls-final.json` 为最终核验器独立复查，未覆盖原始实验结果。`scripts-history/`保存与每轮worker SHA256逐字节相符的源文件。证据ZIP和逐文件SHA256清单在同级封存，校验收据另存。
'''
(h.MIRROR/'README.md').write_text(report);(h.ROOT/'README.md').write_text(report)
print(json.dumps(dict(report=str(h.MIRROR/'README.md'),successful_state_runs=len(states),state_copies=state_copies,
    state_attributed=state_attributed,max_registered=maxproc,exceptions=exceptions)),flush=True)

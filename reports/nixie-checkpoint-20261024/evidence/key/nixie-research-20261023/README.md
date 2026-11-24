# Nixie研究执行包

结论入口：[reports/findings.md](reports/findings.md)。环境：[reports/environment.md](reports/environment.md)。真实诊断迁移：[reports/migration_validation.md](reports/migration_validation.md)。尚未完成事项：[reports/outstanding_issues.md](reports/outstanding_issues.md)。

所有结果标为MEASURED；诊断强制迁移与无诊断基线按metadata中的daemon flags和run_class分开。失败样本保留。

本机一键重放（WSL biubiu，现有仓库/venv；约数分钟，保存新运行，不覆盖旧目录）：

```sh
python3 /home/biubiu/nixie-experiments/research-20261023/scripts/reproduce.py
```

重放会使用仓库当前已打补丁源码进行--locked构建、顺序重启单daemon、执行基线/工作集/逻辑限额/诊断迁移，最后恢复128m/256m/g:0.5/auto-prefetch=false。发现其他注册任务将停止；GPU空闲<1GiB或主机可用内存<768MiB时停止。不会安装依赖/改驱动/自动使用服务器。诊断源码开关默认关闭。请先查看env/final/git-diff.log了解源码修改；本包没有替用户提交或推送Git。

也可分别执行scripts/launcher.py audit、scripts/build_release.py、scripts/launcher.py baseline、scripts/pilot_matrix.py、scripts/post_build_validation.py、scripts/diagnostic_migration.py、scripts/diagnostic_full_residency.py、scripts/finalize.py。scripts/parser.py --run-dir <DIR>重建events，scripts/analyze.py --root <ROOT>重建CSV，scripts/write_reports.py生成报告。保留原始stdout/stderr、commands、metadata、二进制hash、配置和精确退出码。

迁移控制演示只在当前机器、显式启用诊断daemon及HOLD屏障下运行，不能将脚本中的gpu->shm命令直接用于普通daemon或任意活跃进程。

"""CPU-only evidence receipts; does not run, modify or discover GPU workloads."""
import argparse
import hashlib
import json
from pathlib import Path
import shutil

def receipt(path):
    path=Path(path)
    return dict(path=str(path),bytes=path.stat().st_size,sha256=hashlib.sha256(path.read_bytes()).hexdigest())

def main():
    parser=argparse.ArgumentParser();parser.add_argument('--root',type=Path,required=True)
    parser.add_argument('--version',required=True);args=parser.parse_args()
    mirror=Path(__file__).resolve().parents[1];scripts=mirror/'scripts'
    names=['assemble_final_capacity_design.py','test_final_capacity_design.py','aggregate_capacity.py','test_aggregate_capacity.py',
           'build_evidence_index.py','test_evidence_index.py','plot_capacity_completion.py','test_capacity_completion_plot.py',
           'plot_capacity_completion_v2.py','test_capacity_completion_plot_v2.py','freeze_final_aggregate.py']
    snapshot=args.root/'scripts-snapshot'/('final-aggregate-'+args.version)
    snapshot.mkdir(parents=True,exist_ok=False)
    assert snapshot.is_dir()
    for name in names:shutil.copy2(scripts/name,snapshot/name)
    value=dict(version=args.version,scope='CPU-only aggregation, explicit comparison and exact active-window receipt checks; original results unchanged',
               files=[receipt(scripts/name) for name in names],canonical_snapshot=str(snapshot),
               original_plot_v1_preserved=True,formal_window48_blocked_points=24,
               pilot_and_priority_diagnostic_never_performance=True)
    for base in [mirror,args.root]:
        (base/'review').mkdir(exist_ok=True)
        with (base/'review'/('final-aggregate-assembler-freeze-'+args.version+'.json')).open('x') as stream:
            json.dump(value,stream,indent=2)
    old=mirror.parent/'nixie-gap-study-20261023';prior=mirror.parent/'nixie-cublas-20261024'
    inputs=[old/'server-checkpoint1/README.md',old/'server-checkpoint1/thread-export.json',old/'analysis/server_checkpoint1_analysis.json',
            old/'analysis/server_checkpoint1_kernel_intervals.csv',prior/'reference/origins.json',prior/'reference/server-checkpoint1-prior-summary.md']
    origins=json.loads((prior/'reference/origins.json').read_text())
    assert receipt(inputs[0])['sha256']==origins['prior_server_summary_sha256']
    inherited=dict(status='INHERITED_READ_ONLY_USER_PASTED_TRACE',chat='chatgpt-conversation://6adb90c7-d2c8-83ee-a070-eeef49787c85',
                   inputs=[receipt(p) for p in inputs],prior_summary_hash_verified=True,
                   new_server_connection=False,new_server_experiment=False,
                   application_to_current_plan='Positive historical Native+MPS kernel-interval observation; motivates separate WSL CUPTI/negative controls and preserves unverified Nixie+MPS/VMM migration compatibility.')
    content='''# 服务器 checkpoint1：本轮只读继承与应用

本轮明确继承项目聊天 [服务器checkpoint1](chatgpt-conversation://6adb90c7-d2c8-83ee-a070-eeef49787c85) 的用户粘贴终端记录，沿用旧封存导出与解析，不重计为本轮新实验。来源文件 SHA256、旧摘要与上一阶段 origins 的一致性核对见 [继承收据](../reference/server-checkpoint1-inherited.json)。[历史摘要副本](../reference/server-checkpoint1-historical-summary.md) 的时间词和 WSL UNMEASURED 是当时状态，本轮 WSL 已新增独立 CUPTI 证据。

可采纳范围：RTX5090 Native+MPS 小探针的两类 kernel 各六条，设备区间重叠并集 82,447,876 ns；任一 kernel 活动并集 82,450,084 ns。约 99.9973% 只描述该探针活动区间，既不是整段程序重叠比例，也不是 SM 利用率。原始 nsys/sqlite、探针源码、PID/correlation 映射仍未取得。

应用到本轮计划：不再把项目描述为从未观察到任何设备重叠；同时保持服务器与 WSL 来源、设备和版本隔离，WSL 的正负对照、MPS feasibility、CUPTI 与实际应用验证均独立执行。该历史结果不能补齐 WSL 的 SM 共驻证明，也不能证明 Nixie+MPS 的 VMM/同步/迁移兼容。后者仍是独立待验证强基线。

本轮没有建立或声称已有 RTX5090 服务器连接，没有新增服务器 GPU 操作。用户选择先完成 WSL 的授权范围与历史服务器记录严格区分。
'''
    for base in [mirror,args.root]:
        (base/'reference').mkdir(exist_ok=True)
        (base/'reference/server-checkpoint1-inherited.json').write_text(json.dumps(inherited,indent=2)+'\n')
        shutil.copy2(inputs[0],base/'reference/server-checkpoint1-historical-summary.md')
        (base/'review/server-checkpoint1-inheritance.md').write_text(content)
    print(json.dumps(dict(snapshot=str(snapshot),files=len(names),checkpoint1_receipt=inherited['inputs'][0]['sha256'])))

if __name__=='__main__':main()

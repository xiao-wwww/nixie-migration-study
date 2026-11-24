"""CPU-only final assembly and static figures, run only after all GPU trials stop."""
import argparse
from collections import Counter
import json
from pathlib import Path
import shutil
import assemble_final_capacity_design as design_tool
import aggregate_capacity as aggregate_tool
import build_evidence_index as index_tool
import plot_capacity_completion_v2 as figures

def save(path,value):
    with Path(path).open('x',encoding='utf-8') as stream:json.dump(value,stream,indent=2)

def main():
    parser=argparse.ArgumentParser();parser.add_argument('--root',type=Path,required=True)
    parser.add_argument('--name',default='final-capacity-v1');parser.add_argument('--render',action='store_true')
    args=parser.parse_args();root=args.root;out=root/'analysis'/args.name
    out.mkdir(parents=True,exist_ok=False)
    design=design_tool.assemble(root);save(out/'design.json',design)
    if design['errors'] or design['missing_required_sources']:raise RuntimeError(dict(errors=design['errors'],missing=design['missing_required_sources']))
    aggregate=aggregate_tool.assemble(aggregate_tool.inventory(root),design)
    aggregate['design_receipt']=aggregate_tool.receipt(out/'design.json');save(out/'aggregate.json',aggregate)
    if aggregate['errors']:raise RuntimeError(aggregate['errors'])
    payloads={}
    for comparison in figures.COMPARISONS:
        data=figures.payload(design,aggregate,comparison)
        data['input_receipts']=[figures.receipt(out/'design.json'),figures.receipt(out/'aggregate.json')]
        save(out/(comparison+'-figure-data.json'),data);payloads[comparison]=data
        if args.render:figures.render(data,out/comparison)
    index_path=root/'evidence_index.csv'
    if index_path.exists() or index_path.with_suffix('.json').exists():raise FileExistsError('Final evidence index already exists; use a new explicit version rather than overwriting')
    index=index_tool.write_index(root,index_path,[out/'design.json'])
    summary=dict(design=figures.receipt(out/'design.json'),aggregate=figures.receipt(out/'aggregate.json'),
        evidence_index=figures.receipt(index_path),groups=[dict(name=g['name'],role=g['role'],comparison_set=g.get('comparison_set'),
            planned=g['planned_attempts'],attempted=g['requested_attempts'],unexecuted=g['unexecuted_plan_count'],
            cohort_status=g['cohort_status'],source_status_counts=g['source_status_counts'],
            selected_report_status_counts=dict(Counter(e.get('validation_status','MISSING') for e in g['entries'])),
            eligible_completed_runs=g['eligible_completed_runs'],performance_summary_allowed=g['performance_summary_allowed']) for g in aggregate['groups']],
        inventory_run_count=aggregate['total_attempts'],unassigned_diagnostic_run_ids=aggregate['unassigned_run_ids'],
        directory_index_count=index['directory_count'],scope='Counts are per named cohort. No pooled success rate across probes, expected safety refusals, correctness and timing.')
    save(out/'cohort-denominators.json',summary)
    lines=['# 本轮容量与混合实验：最终分组及描述性结果','',
        '最终分组依据固定 design/summary/completion，源结果、所选独立报告和 active-window 文件均按 SHA256 核对。原失败、显式修正版本、拒绝、未执行计划点全部保留；图只使用完整通过 phase 的同监控/版本/工作量点。',
        '', '[显式设计](../analysis/'+args.name+'/design.json) · [完整聚合](../analysis/'+args.name+'/aggregate.json) · [各组分母](../analysis/'+args.name+'/cohort-denominators.json) · [证据目录索引](../evidence_index.csv)',
        '', '## 支持范围内两训练任务的完成时间', '',
        'PERSISTENT_NVML_V2；W8192/W10240，两个实际 MNIST 宽 MLP，各64步、batch128，独立seed对41/42、43/44、45/46。每个数为从同到达到全部训练、评估和hash完成的秒数，包含初始化、排队及显式hold；三个点仅作描述性统计，不作显著性判断。',
        '', '| Width | 策略 | 合格/计划 | 三个完整时间（秒） | 中位数（秒） | 其它结果 |', '|---|---|---|---|---|---|']
    for cell in payloads['CAPACITY_V2_SUPPORTED']['cells']:
        times=', '.join(f"{p['makespan_s']:.3f}" for p in sorted(cell['points'],key=lambda p:p['seed'])) or '—'
        median=f"{cell['medians']['makespan_s']:.3f}" if cell['points'] else '—'
        lines.append(f"| {cell['axis']} | {figures.LABELS[cell['policy']]} | {cell['eligible']}/{cell['planned']} | {times} | {median} | {figures.tally(cell)} |")
    lines += ['', 'Native 静态并发拒绝依据独占峰值之和，属于 NOT_RUN_SAFETY，未强制 OOM。Native operational C=实际空闲−1GiB，Nixie managed预算4096MiB只管VMM大块，另有非managed占用；两者不是相同物理hard cap。cache-aware Native三次加强控制也能保留完整状态并串行完成，因此不能由“拒绝对PASS”推出物理容量优势。',
        '', 'W12288独立035903可行性门曾全数值/迁移验证通过，双真实状态约4.79GiB，159.333s包含慢评估/hash尾部；但正式高点监控安全前提失败，W12288不画性能点、不插值。三job7.187GiB状态点从未GPU执行，BLOCKED_MONITOR_PRECONDITION，不能称整卡物理超额已证明。',
        '', '## 混合应用与停止条件', '',
        '旧24-request Native12与新监控24-request Native12各自完整保留。新V2 Nixie的首个24-request试验source和数值/后端验证通过，但前台与两份完整训练状态无共同窗口，独立INCONCLUSIVE；该phase在1/12停止，剩余11未执行，整phase不进入性能排名。',
        '', '预声明MIXED_WINDOW48_V1固定48请求，uniform1000ms或burst4000ms，32训练步及90/180s期限不变。pilot的Native参考与Hybrid均source PASS，但Hybrid仍无有效共同窗口，phase FAIL。由pilot design的all_prospective_phase_orders保留随后Native12+Nixie12共24点为BLOCKED_WINDOW_PRECONDITION、attempted0。图展示阻塞表，不生成虚构曲线。',
        '', '另有同优先级两例机制诊断时必须单独作为probe，allow_performance=false，不能替换原实验、解封24正式点或混入性能点。精确结果及准入原因见根报告和专项关键路径审计。',
        '', '混合后台seed20/21复用调参，属于固定数据/trace的fresh-process重复，并非完全held-out或盲测。每run的24/48请求p95独立展示；不合并成稳定尾部、P99或显著性论断。Foreground-only没有训练任务，只是延迟参考，不是同工作量加速基线。',
        '', '## 全部分组分母', '', '| Cohort | 状态 | 计划/尝试/未执行 | Source状态 | 所选独立报告 | 性能合格点 |', '|---|---|---|---|---|---|']
    for g in summary['groups']:
        lines.append(f"| {g['name']} | {g['cohort_status']} | {g['planned']}/{g['attempted']}/{g['unexecuted']} | {json.dumps(g['source_status_counts'],sort_keys=True)} | {json.dumps(g['selected_report_status_counts'],sort_keys=True)} | {g['eligible_completed_runs']} |")
    lines += ['', '此表“性能合格点”只表示组内可作描述性汇总，不代表所有组能互比；旧监控、调参、cache控制与新正式性能完全分组。额外归因、关口和profiling仍在目录索引，未分配为正式性能trial的run另列在cohort-denominators.json，绝不从失败分母删除。',
        '', '服务器checkpoint1只读历史证据已按旧封存摘要hash继承并应用：[继承说明](server-checkpoint1-inheritance.md)。它是用户粘贴RTX5090 Native+MPS trace，不能冒充本轮服务器连接、WSL或Nixie+MPS验证。',
        '', '本轮支持受限真实应用正确性、修复后的可审计迁移与退出、若干安全容量控制。G4仍INCONCLUSIVE，G5不进入；物理容量优势、稳定混合SLO改善与跨进程SM同时执行均未得到充分证明。']
    (root/'review/final-capacity-characterization.md').write_text('\n'.join(lines)+'\n')
    mirror=Path(__file__).resolve().parents[1]
    target=mirror/'analysis'/args.name;shutil.copytree(out,target)
    for relative in ['evidence_index.csv','evidence_index.json','review/final-capacity-characterization.md']:
        shutil.copy2(root/relative,mirror/relative)
    print(json.dumps(dict(output=str(out),groups=len(summary['groups']),inventory_runs=aggregate['total_attempts'],index_directories=index['directory_count'],cohorts=summary['groups']),indent=2))

if __name__=='__main__':main()

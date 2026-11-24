"""Plot observed host-clock boundaries from the preserved pressure calibration."""
import hashlib
import json
from pathlib import Path
import matplotlib
matplotlib.use('Agg')
import matplotlib.pyplot as plt
from matplotlib.font_manager import FontProperties

base=Path(__file__).resolve().parent
root=base/'resume-20261118-e2pilot-pressure-03'
out=base/'e2-pilot-03'
font=FontProperties(fname='/mnt/c/Windows/Fonts/msyh.ttc')
def events(path):
    result=[]
    for raw in path.read_text().splitlines():
        if 'NIXIE_EVENT ' in raw: raw=raw.split('NIXIE_EVENT ',1)[1]
        elif not raw.startswith('{'): continue
        result.append(json.loads(raw))
    return result
daemon=events(root/'daemon.trace.log'); a=events(root/'A.log')
ready=json.loads((root/'ready-identities.json').read_text())
trigger=json.loads((root/'trigger.json').read_text())['emitted_ns']
blocks=[e for e in a if e.get('event_type')=='launch_block' and e['monotonic_ns']>trigger]
block=max(blocks,key=lambda e: next(r['duration_ns'] for r in a if r.get('event_type')=='launch_resume' and r['monotonic_ns']>e['monotonic_ns']))
resume=next(e for e in a if e.get('event_type')=='launch_resume' and e['monotonic_ns']>block['monotonic_ns'])
origin=block['monotonic_ns']; ms=lambda ns:(ns-origin)/1e6
assert resume['duration_ns']==resume['monotonic_ns']-origin
copies=[e for e in daemon if e.get('event_type')=='migration_end' and e.get('success') is True and e.get('migration_cycle_id')==4]
assert {(e['source'],e['destination']) for e in copies}=={('gpu','shm'),('shm','hostmem')}
assert sum(e['bytes'] for e in copies if e['source']=='gpu')==256*1024**2
c_enable=next(e for e in daemon if e.get('event_type')=='hybrid_active_set' and e.get('reason')=='enable' and e.get('enabled_pid')==ready['C']['pid'] and e['monotonic_ns']>origin)
a_selected=next(e for e in daemon if e.get('event_type')=='research_policy_selection' and e.get('pid')==ready['A']['pid'] and e['monotonic_ns']>c_enable['monotonic_ns'])
fig,ax=plt.subplots(figsize=(10.5,4.3),dpi=160)
fig.patch.set_facecolor('#fbfcfe'); ax.set_facecolor('#fbfcfe')
ax.broken_barh([(0,ms(resume['monotonic_ns']))],(2.65,.4),facecolors='#bd4e65')
ax.text(242,2.85,f"前台提交阻塞 {ms(resume['monotonic_ns']):.1f} ms",ha='center',va='center',color='white',fontproperties=font,fontsize=11)
for e in copies:
    left=ms(e['monotonic_ns']-e['duration_ns']); duration=e['duration_ns']/1e6
    spill=e['destination']=='hostmem'
    ax.broken_barh([(left,duration)],(1.45,.4),facecolors='#df9e36' if spill else '#318c87')
    if spill:
        ax.text(left+duration/2,1.65,f'额外转存 {duration:.1f} ms',ha='center',va='center',fontproperties=font,fontsize=10)
    else:
        offset=-28 if e['allocation_id']=='1<1>' else 22
        ax.annotate(f'128 MiB 复制\n{duration:.1f} ms',xy=(left+duration/2,1.65),xytext=(left+duration/2+offset,2.15),ha='center',fontproperties=font,fontsize=9,arrowprops={'arrowstyle':'-','color':'#318c87'})
queue_left=ms(c_enable['monotonic_ns']); queue_right=ms(a_selected['monotonic_ns'])
ax.broken_barh([(queue_left,queue_right-queue_left)],(.25,.4),facecolors='#547fb3')
ax.text((queue_left+queue_right)/2,.45,f'C 获准执行 → A 被选中：{queue_right-queue_left:.1f} ms',ha='center',va='center',color='white',fontproperties=font,fontsize=10)
ax.set_yticks([.45,1.65,2.85],['恢复调度','内存搬运','前台 A'],fontproperties=font)
ax.set_xlim(-40,505); ax.set_ylim(-.05,3.25)
ax.set_xlabel('距前台提交开始阻塞的时间（毫秒）',fontproperties=font,labelpad=10)
ax.grid(axis='x',alpha=.15); ax.set_axisbelow(True)
ax.spines[['top','right','left']].set_visible(False);ax.tick_params(axis='y',length=0)
fig.suptitle('E2 校准：约 484 ms 的阻塞包含多段开销',fontproperties=font,fontsize=15,x=.53,y=.97)
fig.text(.12,.015,'单次校准，均为主机观测边界；复制条不代表 GPU DMA 时长，也不代表正式 E2 已通过。',fontproperties=font,fontsize=9,color='#505767')
fig.tight_layout(rect=(0,.055,1,.93))
fig.savefig(out/'pressure-timeline.png');fig.savefig(out/'pressure-timeline.svg')
receipt=dict(origin_ns=origin,blocked_ms=ms(resume['monotonic_ns']),copy_rpc_envelopes=[dict(source=e['source'],destination=e['destination'],allocation_id=e['allocation_id'],duration_ms=e['duration_ns']/1e6) for e in copies],c_enable_to_a_selection_ms=queue_right-queue_left,
    inputs={str(p):hashlib.sha256(p.read_bytes()).hexdigest() for p in [root/'daemon.trace.log',root/'A.log',root/'ready-identities.json',root/'trigger.json']})
(out/'pressure-timeline-data.json').write_text(json.dumps(receipt,indent=2))
print(json.dumps(receipt,ensure_ascii=False))

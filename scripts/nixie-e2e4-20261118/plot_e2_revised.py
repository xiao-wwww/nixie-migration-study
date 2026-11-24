"""Export a static scientific summary of every paired E2 run."""
import json
from pathlib import Path
import matplotlib
matplotlib.use('Agg')
import matplotlib.pyplot as plt

ROOT=Path(__file__).resolve().parent/'e2-revised-formal-01'
data=json.loads((ROOT/'cohort-re-audit-v2.json').read_text())
plt.rcParams.update({'font.size':10,'axes.spines.top':False,'axes.spines.right':False})
fig,axes=plt.subplots(1,3,figsize=(13.8,4.6),layout='constrained')
colors={'a-c':'#7c91ac','roomy':'#2865a8','pressure':'#dc7135'}
labels={'a-c':'A + trigger C','roomy':'A + B + C, no migration','pressure':'A + B + C, B migrated'}
for offset,condition in zip((-.24,0,.24),colors):
    runs=sorted((r for r in data['runs'] if r['condition']==condition),key=lambda r:r['repeat'])
    axes[0].bar([r['repeat']+offset for r in runs],[r['metrics']['e2e_ms']['p95'] for r in runs],
                width=.23,color=colors[condition],label=labels[condition])
    for r in runs:
        waits=r['metrics']['measured_kernel_wait_ms']
        if waits:axes[1].scatter(r['repeat']+offset,max(waits),color=colors[condition],s=44)
axes[0].set(title='Request latency, all 15 runs',ylabel='Per-run P95 (ms)',ylim=(0,350))
axes[0].legend(frameon=False,fontsize=8,loc='lower left')
axes[1].set(title='Observed kernel submission blocking',ylabel='Maximum measured wait (ms)',ylim=(295,340))
paired=data['paired']
axes[2].plot([p['repeat'] for p in paired],[p['pressure_minus_roomy_p95_ms'] for p in paired],
             marker='o',color='#8c488e',label='Pressure minus no-migration P95')
for p in paired:
    if p['complete_triplet_pass']:
        axes[2].scatter(p['repeat'],p['pending_kernel_copy_rpc_overlap_ms'],s=54,marker='s',color='#dc7135')
axes[2].scatter([],[],s=54,marker='s',color='#dc7135',label='Copy RPC overlap with kernel wait')
axes[2].set(title='Paired extra latency and overlap',ylabel='Time (ms)',ylim=(0,28))
axes[2].legend(frameon=False,fontsize=8,loc='lower left')
for ax in axes:
    ax.set_xticks(range(1,6),['1','2','3','4*','5']);ax.set_xlabel('Paired repeat');ax.grid(axis='y',alpha=.18);ax.set_axisbelow(True)
fig.suptitle('RTX 5060 Laptop / WSL2: revised E2, 256 MiB B, 768 MiB SHM',fontsize=14)
fig.supxlabel('14/15 scene gates passed; repeat 4 pressure did not cover a pending kernel. All 15 numerical/protocol checks passed.\n'
               'Missing kernel observations are not zero waits. CPU/RPC envelopes do not establish hardware DMA overlap.',fontsize=9)
fig.savefig(ROOT/'paired-results.png',dpi=180)
fig.savefig(ROOT/'paired-results.pdf')
print(str(ROOT/'paired-results.png'))

"""CPU-only aggregation and a scientific figure from completed evidence."""
import argparse,csv,hashlib,json,re,statistics,time
from pathlib import Path

def fit(rows):
    if len(rows)<2:return None
    xs=[(r['device_begin_ns']+r['device_end_ns'])//2 for r in rows]
    ys=[(r['cupti_start_ns']+r['cupti_end_ns'])//2 for r in rows]
    x0=xs[0];y0=ys[0];x=[v-x0 for v in xs];y=[v-y0 for v in ys]
    xm=statistics.mean(x);ym=statistics.mean(y);den=sum((v-xm)**2 for v in x)
    if not den:return None
    slope=sum((a-xm)*(b-ym) for a,b in zip(x,y))/den;intercept=ym-slope*xm
    residuals=[b-(slope*a+intercept) for a,b in zip(x,y)]
    return dict(x_device_origin_ns=x0,y_cupti_origin_ns=y0,slope=slope,intercept_relative_ns=intercept,
        frequency_difference_ppm=(slope-1)*1e6,max_abs_midpoint_residual_ns=max(map(abs,residuals)),
        rmse_ns=(sum(v*v for v in residuals)/len(residuals))**.5,
        independently_bounded_error_ns=None,
        limitation='Empirical in-sample affine fit to kernel midpoints. Launch/retirement instrumentation and GPU interpolation error remain; residual is not an external error guarantee.')

def main(a):
    out=a.output;out.mkdir(parents=True,exist_ok=False);rows=[];fits=[]
    for path in sorted((a.base/'cupti-runs').glob('*/payload/cupti-overlap.json')):
        r=json.loads(path.read_text());name=path.parent.parent.name
        limit=re.search(r'limit([^\-]+)',name).group(1);run=int(re.search(r'-r(\d+)$',name).group(1))
        rows.append(dict(run_name=name,backend=r['backend'],mode=r['mode'],limit=limit,repetition=run,
            data_status=r['data_status'],kernel_count=r['kernel_count'],
            cupti_envelope_overlap_ns=r['cupti_activity_envelope_overlap_ns'],
            internal_envelope_overlap_ns=r['internal_globaltimer_envelope_overlap_ns'],
            short_progress_span_overlap_ns=r['internal_short_progress_span_overlap_ns'],
            actual_simultaneous_sm_execution=r['actual_simultaneous_sm_execution'],errors=r['errors']))
        pids=sorted({k['pid'] for k in r['kernels']})
        fits.append(dict(run_name=name,per_process={str(pid):fit([k for k in r['kernels'] if k['pid']==pid]) for pid in pids},
            common_all_processes_fit=fit(r['kernels']),original_report_sha256=hashlib.sha256(path.read_bytes()).hexdigest()))
    (out/'summary.json').write_text(json.dumps(dict(timestamp_ns=time.time_ns(),gpu_actions=False,rows=rows),indent=2)+'\n')
    (out/'empirical-clock-fits.json').write_text(json.dumps(fits,indent=2)+'\n')
    if rows:
        with (out/'summary.csv').open('w',newline='') as f:
            wr=csv.DictWriter(f,fieldnames=list(rows[0]));wr.writeheader();wr.writerows(rows)
    if a.plot:
        import matplotlib;matplotlib.use('Agg')
        import matplotlib.pyplot as plt
        configs=[('native','single-stream-pair','None','Native: one stream'),('native','dual-stream','None','Native: two streams'),
            ('native','two-process','None','Native: two processes'),('nixie','two-process','1','Nixie: two processes, 1 slot'),
            ('nixie','two-process','2','Nixie: two processes, 2 slots')]
        fig,axes=plt.subplots(len(configs),1,figsize=(10,9),constrained_layout=True)
        for ax,(backend,mode,limit,title) in zip(axes,configs):
            chosen=next((r for r in rows if (r['backend'],r['mode'],r['limit'],r['repetition'])==(backend,mode,limit,0)),None)
            if not chosen:ax.text(.1,.5,'No completed record');continue
            payload=a.base/'cupti-runs'/chosen['run_name']/'payload';kernels=[]
            for p in sorted(payload.glob('task*/workload/result.json')):
                kernels.extend(k for k in json.loads(p.read_text())['kernels'] if k['round']==0)
            groups=sorted({k['pid'] if mode=='two-process' else k['lane'] for k in kernels});origin=min(k['begin_device_ns'] for k in kernels)
            for k in kernels:
                group=k['pid'] if mode=='two-process' else k['lane'];y=groups.index(group)
                begin=(k['begin_device_ns']-origin)/1e6;end=(k['end_device_ns']-origin)/1e6
                ax.plot([begin,end],[y,y],color='#d0d5dc',lw=12,solid_capstyle='butt',zorder=1)
                ax.scatter([(s[0]-origin)/1e6 for s in k['samples']],[y]*len(k['samples']),s=2,
                    color=['#1167a8','#c95b20'][y],edgecolors='none',rasterized=True,zorder=2)
            ax.set_title(title,loc='left',fontsize=11);ax.set_yticks([0,1],['A','B']);ax.set_ylim(-.65,1.65)
            ax.set_xlabel('Device globaltimer from first kernel in this run (ms)');ax.grid(axis='x',alpha=.18)
        fig.suptitle('Observed kernel progress samples — first repetition, first round',fontsize=13)
        fig.supxlabel('Gray: internal kernel envelope (includes preemption). Colored points: device progress samples.\nSample gaps and interval intersections do not establish simultaneous SM issue.',fontsize=9)
        fig.savefig(out/'device-progress.png',dpi=170);fig.savefig(out/'device-progress.pdf');plt.close(fig)
    print(json.dumps(dict(runs=len(rows),valid=sum(x['data_status']=='VALID_CUPTI_ACTIVITY_AND_DEVICE_SAMPLES' for x in rows),output=str(out))))

if __name__=='__main__':
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('--base',type=Path,default=Path('/home/biubiu/nixie-experiments/wsl-completion-20261024'))
    p.add_argument('--output',type=Path,required=True);p.add_argument('--plot',action='store_true');main(p.parse_args())

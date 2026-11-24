"""Export E5 descriptive paired figures and actual host timelines, offline only.

Uses bundled ReportLab vector graphics and Pillow for matching raster previews.
Consumes the existing summary v1; changes no experiment or audit gate. Execute
only after all GPU cases stop. Incomplete cases remain visible in denominators.
"""
import argparse
import hashlib
import json
import math
from pathlib import Path
import statistics
from reportlab.graphics.shapes import Drawing, Rect, Line, Circle, String, PolyLine
from reportlab.graphics import renderSVG
from reportlab.lib.colors import HexColor, Color
from PIL import Image, ImageDraw, ImageFont

COLORS={1:'#1670b7',2:'#d66b12',3:'#228244'}
STRATEGIES=('wait','global','local')
GRAY='#73808d';BLACK='#25313c';GRID='#dce2e7'
PALETTE=dict(A='#1670b7',B='#d66b12',C='#228244',hold='#aab3bd',RPC='#c52f38',validation='#8349a7')


def sha(path):return hashlib.sha256(Path(path).read_bytes()).hexdigest()
def text(d,x,y,value,size=11,color=BLACK,anchor='start'):
    d.add(String(x,y,str(value),fontName='Helvetica',fontSize=size,fillColor=HexColor(color),textAnchor=anchor))
def line(d,x1,y1,x2,y2,color=BLACK,width=1,dash=None):
    d.add(Line(x1,y1,x2,y2,strokeColor=HexColor(color),strokeWidth=width,strokeDashArray=dash))
def circle(d,x,y,color,r=3,filled=True):
    d.add(Circle(x,y,r,fillColor=HexColor(color) if filled else None,strokeColor=HexColor(color),strokeWidth=1.2))
def tick_max(value):
    if value<=0:return 1
    power=10**math.floor(math.log10(value));scaled=value/power
    return next((n*power for n in (1,1.5,2,2.5,3,4,5,6,8,10) if n>=scaled),10*power)
def label(value):return f'{value:g}' if abs(value)<1000 else f'{value:,.0f}'


def panel(d,box,cases,title,key,unit,divisor=1,extra_key=None):
    x,y,w,h=box;good=[c for c in cases if c['state']=='PASS']
    text(d,x,y+h+20,title,12);text(d,x,y+h+5,unit+'; colored points = paired repeats',9,GRAY)
    keys=[key]+([extra_key] if extra_key else [])
    values=[c['metrics'].get(k) for c in good for k in keys]
    top=tick_max(max([v/divisor for v in values if isinstance(v,(int,float))]+[1])*1.06)
    def px(index,repeat):return x+25+index*(w-50)/2+(repeat-2)*4
    def py(value):return y+value/divisor/top*h
    for i in range(5):
        yy=y+h*i/4;line(d,x,yy,x+w,yy,GRID,.6);text(d,x-6,yy-3,label(top*i/4),8,GRAY,'end')
    line(d,x,y,x+w,y,GRAY,.8)
    for index,strategy in enumerate(STRATEGIES):
        cell=[c for c in cases if c['strategy']==strategy];passed=sum(c['state']=='PASS' for c in cell)
        text(d,px(index,2),y-16,strategy,10,BLACK,'middle');text(d,px(index,2),y-29,f'{passed}/{len(cell)} PASS',8,GRAY,'middle')
    for repeat in (1,2,3):
        rows={c['strategy']:c for c in good if c['repeat']==repeat};complete=set(rows)==set(STRATEGIES)
        for metric in keys:
            points=[]
            for index,strategy in enumerate(STRATEGIES):
                c=rows.get(strategy);value=(c or {}).get('metrics',{}).get(metric)
                if isinstance(value,(int,float)):
                    point=(px(index,repeat),py(value));points.append(point);circle(d,*point,COLORS[repeat],r=2.6,filled=metric==key)
            if complete and len(points)==3:
                for left,right in zip(points,points[1:]):line(d,*left,*right,COLORS[repeat],.65,dash=[3,2] if metric==extra_key else None)
    if extra_key:text(d,x,y-45,'filled: compute end; hollow/dashed: validated',8,GRAY)


def paired_figure(summary):
    width,height=1840,850;d=Drawing(width,height)
    text(d,50,810,'E5: three paired repeats per arrival pattern',22)
    counts=', '.join(f'{k}={v}' for k,v in summary['case_state_counts'].items())
    text(d,50,786,f"Planned {summary['planned_cases']} cases | {counts} | descriptive measurements; no stable tail-latency claim",12)
    for repeat in (1,2,3):circle(d,1270+(repeat-1)*120,811,COLORS[repeat],4);text(d,1282+(repeat-1)*120,807,f'repeat {repeat}',11)
    panels=[('A mean response','A_response_scheduled_mean_ms','milliseconds',1,None),
        ('A mean verified TTFT','A_TTFT_verified_scheduled_mean_ms','milliseconds',1,None),
        ('C arrival to admission','C_scheduled_to_worker_admission_ms','milliseconds',1,None),
        ('B training complete','B_compute_end_from_epoch_ms','seconds from common epoch',1000,None),
        ('All tasks complete','all_compute_complete_from_epoch_ms','seconds from common epoch',1000,'all_independent_validation_complete_from_epoch_ms')]
    for row,arrival in enumerate(('steady','burst')):
        baseline=470-row*350;text(d,50,baseline+265,arrival.upper(),15)
        cases=[c for c in summary['cases'] if c['arrival']==arrival]
        for col,(title,key,unit,divisor,extra) in enumerate(panels):panel(d,(65+col*355,baseline,285,215),cases,title,key,unit,divisor,extra)
    text(d,50,45,'A times include full-logit verification. C admission is worker-observed; permission and first effective optimizer update are separate in the data.',11,GRAY)
    text(d,50,26,'B has a constructed pre-epoch checkpoint. Missing/failed cells are excluded from values but retained above; lines require a full PASS triplet.',11,GRAY)
    return d


def timeline_panel(d,box,cases,limit,title):
    x,y,w,h=box;lane=h/max(len(cases),1)
    def px(seconds):return x+seconds/limit*w
    text(d,x,y+h+20,title,12)
    for n in range(7):
        sec=limit*n/6;xx=px(sec);line(d,xx,y,xx,y+h,GRID,.6);text(d,xx,y-16,label(round(sec,2)),9,GRAY,'middle')
    text(d,x+w/2,y-33,'seconds from this case common epoch',10,GRAY,'middle')
    def segment(start,end,yy,color,height=4):
        lo=max(0,start);hi=min(limit,end)
        if hi>lo:d.add(Rect(px(lo),yy-height/2,px(hi)-px(lo),height,fillColor=HexColor(color),strokeColor=None))
    for i,c in enumerate(cases):
        yy=y+h-(i+.5)*lane;text(d,x-10,yy-3,f"r{c['repeat']} {c['strategy']}",10,BLACK,'end')
        line(d,x,yy-lane*.48,x+w,yy-lane*.48,GRID,.5)
        if c['state']!='PASS':text(d,x+6,yy,c['state'],10,PALETTE['RPC']);continue
        epoch=c['timelines']['epoch_ns'];seconds=lambda ns:(ns-epoch)/1e9
        m=c['metrics'];t=c['timelines']
        for request in c['A_requests']:segment(seconds(request['service_start_ns']),seconds(request['done_ns']),yy+9,PALETTE['A'],4)
        segment(0,seconds(t['B_host_hold_end_ns']),yy,PALETTE['hold'],2)
        b_end=seconds(t['B_compute_end_ns']);b_start=b_end-m['B_training_span_ms']/1000
        segment(b_start,b_end,yy,PALETTE['B'],5)
        c_arrival=seconds(t['C_scheduled_ns']);admitted=seconds(t['C_worker_admission_ns']);first=seconds(t['C_first_step_start_ns']);c_end=seconds(t['C_compute_end_ns'])
        segment(c_arrival,admitted,yy-9,PALETTE['hold'],2);segment(admitted,first,yy-9,'#a6d0b3',4);segment(first,c_end,yy-9,PALETTE['C'],5)
        for window in c['migration_windows']:
            for ns in (window['host_rpc_begin_ns'],window['host_rpc_end_ns']):
                sec=seconds(ns)
                if 0<=sec<=limit:line(d,px(sec),yy-15,px(sec),yy+15,PALETTE['RPC'],.6)
        for key,color,filled in [('all_compute_complete_from_epoch_ms',BLACK,True),('all_worker_exits_observed_from_epoch_ms',GRAY,False),('all_independent_validation_complete_from_epoch_ms',PALETTE['validation'],False)]:
            value=m.get(key)
            if isinstance(value,(int,float)) and 0<=value/1000<=limit:circle(d,px(value/1000),yy,color,2.8,filled)


def timeline_figure(summary,arrival):
    cases=sorted([c for c in summary['cases'] if c['arrival']==arrival],key=lambda c:(c['repeat'],STRATEGIES.index(c['strategy'])))
    height=210+max(len(cases),1)*46;width=1730;d=Drawing(width,height)
    text(d,45,height-38,f'E5 actual host timelines: {arrival}',22)
    text(d,45,height-62,'All planned repeats are shown. Display order groups matched repeats; it is not the execution order.',11,GRAY)
    good=[c for c in cases if c['state']=='PASS']
    bc_end=max([c['metrics']['B_compute_end_from_epoch_ms']/1000 for c in good]+[10])
    zoom=max(12,math.ceil(bc_end/2)*2)
    full=max([c['metrics']['controller_complete_from_epoch_ms']/1000 for c in good]+[50]);full=math.ceil(full/5)*5
    h=max(len(cases),1)*46
    timeline_panel(d,(145,105,690,h),cases,zoom,'Admission and B/C progress (zoom)')
    timeline_panel(d,(1010,105,670,h),cases,full,'Full service, process exit and numerical validation')
    text(d,45,49,'Each row: top blue = A service; center gray/orange = B hold/training; bottom gray/pale green/green = C wait/initialization/training.',10,GRAY)
    text(d,45,32,'Red ticks = copy RPC boundaries. Filled black = all compute done; gray ring = all exits observed; purple ring = independent validation done.',10,GRAY)
    text(d,45,15,'Queued A requests may overlap copy windows. Host timestamps do not establish GPU DMA overlap; pre-epoch warmup is outside these axes.',10,GRAY)
    return d


def raster_preview(drawing,path,scale=1.5):
    """Rasterize this script's simple vector primitives without extra packages."""
    image=Image.new('RGB',(round(drawing.width*scale),round(drawing.height*scale)),'white');draw=ImageDraw.Draw(image)
    font_path=Path('C:/Windows/Fonts/arial.ttf')
    if not font_path.exists():raise RuntimeError('Expected existing Windows Arial font unavailable')
    def point(x,y):return (x*scale,(drawing.height-y)*scale)
    def color(value):
        if value is None:return None
        return tuple(round(v*255) for v in (value.red,value.green,value.blue))
    for shape in drawing.contents:
        fill=color(getattr(shape,'fillColor',None));stroke=color(getattr(shape,'strokeColor',None));width=max(1,round(getattr(shape,'strokeWidth',1)*scale))
        if isinstance(shape,String):
            font=ImageFont.truetype(str(font_path),round(shape.fontSize*scale));anchor={'start':'ls','middle':'ms','end':'rs'}.get(shape.textAnchor,'ls')
            draw.text(point(shape.x,shape.y),shape.text,fill=fill,font=font,anchor=anchor)
        elif isinstance(shape,Rect):
            draw.rectangle([point(shape.x,shape.y+shape.height),point(shape.x+shape.width,shape.y)],fill=fill,outline=stroke,width=width)
        elif isinstance(shape,Circle):
            draw.ellipse([point(shape.cx-shape.r,shape.cy+shape.r),point(shape.cx+shape.r,shape.cy-shape.r)],fill=fill,outline=stroke,width=width)
        elif isinstance(shape,Line):
            a=point(shape.x1,shape.y1);b=point(shape.x2,shape.y2);dash=shape.strokeDashArray
            if dash:
                length=math.hypot(b[0]-a[0],b[1]-a[1]);pos=0;i=0
                while pos<length:
                    end=min(length,pos+dash[i%len(dash)]*scale)
                    if i%2==0 and length:draw.line([(a[0]+(b[0]-a[0])*pos/length,a[1]+(b[1]-a[1])*pos/length),(a[0]+(b[0]-a[0])*end/length,a[1]+(b[1]-a[1])*end/length)],fill=stroke,width=width)
                    pos=end;i+=1
            else:draw.line([a,b],fill=stroke,width=width)
        else:raise TypeError('Unsupported preview primitive: '+type(shape).__name__)
    image.save(path)


def main():
    parser=argparse.ArgumentParser(description=__doc__);parser.add_argument('--summary',required=True);parser.add_argument('--output-dir',required=True)
    args=parser.parse_args();source=Path(args.summary);output=Path(args.output_dir)
    if output.exists():raise ValueError('Existing figures preserved; choose a new output directory')
    summary=json.loads(source.read_text(encoding='utf-8-sig'))
    if summary.get('schema')!='e5-descriptive-results-v1':raise ValueError('Explicit frozen summary-v1 input required')
    output.mkdir(parents=True)
    figures={'paired-results':paired_figure(summary),'timeline-steady':timeline_figure(summary,'steady'),'timeline-burst':timeline_figure(summary,'burst')}
    exported={}
    for name,drawing in figures.items():
        svg=output/(name+'.svg');png=output/(name+'.png');renderSVG.drawToFile(drawing,str(svg));raster_preview(drawing,png)
        exported[name]=dict(svg_sha256=sha(svg),png_sha256=sha(png),width=drawing.width,height=drawing.height)
    receipt=dict(schema='e5-descriptive-figures-v1',summary_path=str(source.resolve()),summary_sha256=sha(source),plotter_sha256=sha(__file__),planned_cases=summary['planned_cases'],case_state_counts=summary['case_state_counts'],figures=exported,method=summary['method'],formal_authorization_changed=False,limits=['Points are individual observed repeats; connecting lines show matching seeds, not continuous interventions.','Only complete PASS triplets receive connecting lines; failures remain in denominators and timelines.','No stable P95/P99, confidence interval, significance, hardware DMA overlap or overall-optimality claim.'])
    with (output/'figure-receipt.json').open('x',encoding='utf-8') as stream:json.dump(receipt,stream,indent=2);stream.write('\n')
    print(json.dumps(dict(output_dir=str(output),planned_cases=summary['planned_cases'],case_state_counts=summary['case_state_counts'])))


if __name__=='__main__':main()

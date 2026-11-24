"""Build the human checkpoint report from reviewed sealed experiment findings."""
from pathlib import Path
import json
from docx import Document
from docx.shared import Inches, Pt, RGBColor
from docx.enum.text import WD_ALIGN_PARAGRAPH, WD_LINE_SPACING
from docx.enum.table import WD_TABLE_ALIGNMENT, WD_CELL_VERTICAL_ALIGNMENT
from docx.oxml import OxmlElement
from docx.oxml.ns import qn

ROOT = Path(__file__).resolve().parents[1]
ART = ROOT.parent
SRC = ART/'nixie-wsl-completion-20261024'
OUT = ROOT/'reports'/'Nixie_研究进展_Checkpoint_20261024.docx'
OUT.parent.mkdir(parents=True, exist_ok=True)
FONT = 'Microsoft YaHei'
doc = Document()
sec = doc.sections[0]
sec.page_width=Inches(8.5); sec.page_height=Inches(11)
sec.top_margin=Inches(.65); sec.bottom_margin=Inches(.65)
sec.left_margin=Inches(.78); sec.right_margin=Inches(.78)
sec.footer_distance=Inches(.28)

def setfont(style, size, bold=False, color='000000'):
    s=doc.styles[style]; s.font.name=FONT; s.font.size=Pt(size)
    s.font.bold=bold; s.font.italic=False; s.font.underline=False; s.font.color.rgb=RGBColor.from_string(color)
    rpr=s.element.get_or_add_rPr(); fonts=rpr.find(qn('w:rFonts'))
    if fonts is None: fonts=OxmlElement('w:rFonts'); rpr.insert(0,fonts)
    for key in list(fonts.attrib):
        if 'Theme' in key or 'theme' in key: del fonts.attrib[key]
    for key in ['ascii','hAnsi','eastAsia','cs']: fonts.set(qn('w:'+key),FONT)
    ppr=s.element.get_or_add_pPr()
    if ppr is not None:
        for border in ppr.findall(qn('w:pBdr')): ppr.remove(border)
        for snap in ppr.findall(qn('w:snapToGrid')): ppr.remove(snap)
        snap=OxmlElement('w:snapToGrid');snap.set(qn('w:val'),'0');ppr.append(snap)
    s.paragraph_format.page_break_before=False
    for c in rpr.findall(qn('w:color')):
        for k in list(c.attrib):
            if 'theme' in k: del c.attrib[k]
    return s

normal=setfont('Normal',11)
normal.paragraph_format.line_spacing=Pt(15.5)
normal.paragraph_format.space_after=Pt(5)
normal.paragraph_format.widow_control=True
for name,size in [('Title',23),('Subtitle',12),('Heading 1',17),('Heading 2',12.5)]:
    s=setfont(name,size,name!='Subtitle');s.paragraph_format.space_before=Pt(10 if name=='Heading 2' else 0)
    s.paragraph_format.space_after=Pt(8);s.paragraph_format.keep_with_next=True
    s.paragraph_format.line_spacing=1.08
for name,size in [('Caption',9),('Source',8.5)]:
    if name not in doc.styles: doc.styles.add_style(name,1)
    s=setfont(name,size,color='4C5660');s.paragraph_format.space_after=Pt(5)
    s.paragraph_format.line_spacing=Pt(11)
doc.core_properties.title='Nixie 研究进展与实验检查点报告'
doc.core_properties.subject='2026年10月24日 WSL 实验检查点'
doc.core_properties.author='Nixie 项目实验记录'
doc.core_properties.keywords='Nixie, WSL, checkpoint, correctness, capacity, evidence'
footer=sec.footer.paragraphs[0]; footer.alignment=WD_ALIGN_PARAGRAPH.CENTER
rr=footer.add_run('Nixie 实验检查点    ');rr.font.size=Pt(8.5)
field=OxmlElement('w:fldSimple');field.set(qn('w:instr'),'PAGE');footer._p.append(field)

def p(text, bold_lead=None, style=None):
    par=doc.add_paragraph(style=style)
    if bold_lead and text.startswith(bold_lead):
        par.add_run(bold_lead).bold=True;par.add_run(text[len(bold_lead):])
    else:par.add_run(text)
    return par

def heading(text): doc.add_heading(text,1)
def sub(text): doc.add_heading(text,2)
def page(text):
    par=doc.add_heading(text,1)
    par.paragraph_format.page_break_before=True
def source(text): p('证据来源  '+text,style='Source')

def table(headers, rows, widths, size=10):
    t=doc.add_table(rows=1,cols=len(headers));t.alignment=WD_TABLE_ALIGNMENT.CENTER;t.autofit=False
    pr=t._tbl.tblPr
    borders=OxmlElement('w:tblBorders')
    for key in ['top','left','bottom','right','insideH','insideV']:
        e=OxmlElement('w:'+key);e.set(qn('w:val'),'single');e.set(qn('w:sz'),'5');e.set(qn('w:color'),'D9D9D9');borders.append(e)
    pr.append(borders)
    for c,w in zip(t.columns,widths):c.width=Inches(w)
    for ri,values in enumerate([headers]+rows):
        cells=t.rows[0].cells if ri==0 else t.add_row().cells
        trpr=t.rows[ri]._tr.get_or_add_trPr();trpr.append(OxmlElement('w:cantSplit'))
        if ri==0:trpr.append(OxmlElement('w:tblHeader'))
        for j,(cell,value,w) in enumerate(zip(cells,values,widths)):
            cell.width=Inches(w);cell.vertical_alignment=WD_CELL_VERTICAL_ALIGNMENT.CENTER
            tcpr=cell._tc.get_or_add_tcPr();margins=OxmlElement('w:tcMar')
            for k,v in [('top',90),('bottom',90),('left',100),('right',100)]:
                e=OxmlElement('w:'+k);e.set(qn('w:w'),str(v));e.set(qn('w:type'),'dxa');margins.append(e)
            tcpr.append(margins)
            shade=OxmlElement('w:shd');shade.set(qn('w:fill'),'243F54' if ri==0 else ('F3F6F8' if ri%2==0 else 'FFFFFF'));tcpr.append(shade)
            par=cell.paragraphs[0];par.paragraph_format.space_after=Pt(0);par.paragraph_format.line_spacing=Pt(14)
            par.alignment=WD_ALIGN_PARAGRAPH.CENTER if ri==0 or (j>0 and len(str(value))<30) else WD_ALIGN_PARAGRAPH.LEFT
            run=par.add_run(str(value));run.font.name=FONT;run.font.size=Pt(size);run.bold=ri==0
            if ri==0:run.font.color.rgb=RGBColor(255,255,255)
    gap=doc.add_paragraph();gap.paragraph_format.space_after=Pt(3)
    gap.paragraph_format.line_spacing=Pt(2);gap.add_run().font.size=Pt(1)
    return t

def figure(path, caption, width=6.7):
    par=doc.add_paragraph();par.alignment=WD_ALIGN_PARAGRAPH.CENTER
    par.paragraph_format.line_spacing=1.0
    par.paragraph_format.space_after=Pt(3);par.paragraph_format.keep_with_next=True
    r=par.add_run();shape=r.add_picture(str(path),width=Inches(width))
    shape._inline.docPr.set('descr',caption)
    p(caption,style='Caption')

# 1 — readable opening, no separate decorative cover.
doc.add_paragraph('Nixie 研究进展与实验检查点报告',style='Title')
doc.add_paragraph('复现 修复 容量验证与研究判断',style='Subtitle')
p('检查点日期  2026 年 10 月 24 日    时区  Asia Shanghai')
p('截至本次检查点，Nixie 已在现有 Windows 与 WSL2 环境中完成受控复现、cuBLAS 调用覆盖修复、真实应用状态验证、退出竞态处理以及容量与设备活动实验。可以确认的是受支持路径的正确性和迁移可行性；尚不能确认物理显存容量收益、跨进程 SM 同时执行或新的稳定端到端优势。')
p('研究判断仍为 INCONCLUSIVE，即现有证据不足以支持或否定候选研究方向；暂不进入 G5 新机制开发。工程修复、工具采集恢复和实验通过次数不能替代研究缺口与强基线比较。',bold_lead='研究判断仍为 INCONCLUSIVE')
table(['关键问题','当前结论','对应证据'],[
 ['真实应用是否算对','受限配置下通过','完整 token 和 logits、逐步 loss、模型与 Adam 状态'],
 ['退出和迁移能否安全收尾','修复后回归通过','5 轮退出修复回归及独立死亡取消验证'],
 ['容量或完成时间是否改善','尚未证明','新容量对照中 Native FIFO 更快；安全拒绝不是 OOM'],
 ['GPU 是否真正同时计算','仍为 UNKNOWN','活动区间可交叠，但不足以证明 SM 同时执行'],
 ['混合负载缺口是否成立','仍需验证','优先级阻塞已定位；完整公平对照仍未完成']
],[1.55,1.6,3.65],10)
p('本报告供研究讨论和人工阅读，说明结果的含义与下一步判断条件。配套 Markdown 提供 Work 接续所需的路径、版本、配置、核验入口和停止规则。证据包保留旧归档、代表性原始日志、全部关键汇总和失败记录。')
p('阅读路线  第 2 至 4 节说明已有工作与修复；第 5 至 8 节解释容量、混合负载和设备证据；第 9 至 11 节给出研究判断、后续顺序与证据定位。')
source('[W1] 最新 WSL README、研究判断与最终校验；[E1] 既有封存清单。运行状态均为相应采样或封存时记录，接续前应现场复核。')

# 2 — inherited history and attribution.
page('2 从最初复现到 Research C')
sub('最初双进程复现解决了运行基础')
p('早期双任务脚本混入了 shell 写文件语句，导致两任务 SyntaxError。干净覆盖脚本并通过编译检查后，两个 1024×1024 FP32 CUDA 矩阵任务分别得到期望值 1024 和 2048，均以退出码 0 完成。30 秒计算加 10 秒保持窗口期间，9 个状态观察点出现 2 procs。此证据证明两进程注册与算术正确，不能单独证明迁移或设备并行。')
sub('Research A 和 B 建立了成本模型与调度比较')
p('Research A 使用字节数和物理 buffer 数量预测复制服务时间。Research B 的独立验证中，GPU→SHM 与 SHM→GPU 的 WAPE 分别为 10.23% 和 6.06%。预测目标是逐 buffer 操作时间之和，不是完整回收关键路径。')
p('Research B 六种策略各运行 6 轮。allocation 相比同时间片 FIFO，迁移量减少 40.95%，完成时间缩短 6.03%；最长许可等待中位数却由 739.1ms 增至 1676.6ms，完成时间也未超过 bytes-only。成本模型值得保留，但尚不能据此作为主要研究贡献。')
sub('Research C 提供了受控协议基础')
p('C 阶段正常工作负载共 35 轮，33 PASS、2 FAIL；最终 v3 独立组为 25/25 通过。协议包括组准入、全组暂停与排空、Host 提交许可及 GPU↔SHM 迁移。最终 v3 的通过数不覆盖旧失败，也不能证明任意 CUDA 应用均受支持。')
table(['旧 v3 指标','Native','Temporal','Hybrid'],[
 ['完成时间中位数 秒','3.168','10.652','5.362'],
 ['每种配置独立运行数','5','5','5'],
 ['全轮迁移量 MiB','不作同预算比较','5152','2688']
],[2.5,1.43,1.43,1.44],10)
p('旧 Hybrid 相对 Temporal 快 49.67%，但相对 Native 慢 69.23%。每任务 500 次更新都带 5ms 人为停留，物理显存仍有大量余量。后续两批各 30 轮归因实验中，清洁复核的 288MiB 预算下，有停留时改善 48.47%，去掉停留后为 18.06%；512MiB 无迁移且有停留时仍改善 49.91%。因此，旧约一半提速不能独立归因于迁移减少或 GPU 并行。')
source('[H1] concurrent summary；[H2] Research A B README；[H3] Hybrid v3 README；[H4] gap checkpoint2 README 与归因表。以上为继承的固定版本结果。')

# 3 — supported workload and API boundary.
page('3 环境与真实应用支持范围')
table(['项目','已记录配置'],[
 ['执行平台','Windows 与 WSL2 Ubuntu 22.04，用户 biubiu'],
 ['设备','RTX 5060 Laptop，8151MiB 约 7.96GiB，driver 610.74'],
 ['框架','PyTorch 2.9.1+cu128；cuBLAS 12.8.4.1'],
 ['仓库与版本','/home/biubiu/Nixie；HEAD eebf5839…；保留已有 dirty 改动'],
 ['真实应用','Pythia 14M FP32 eager 推理；MNIST MLP 与 Adam 训练'],
 ['比较设置','固定输入与 seed，关闭 TF32，受控单 Host 提交线程与 primary context']
],[1.5,5.3],10)
sub('cuBLAS 覆盖修复完成了 G2 的必要前提')
p('六个 LP64 入口增加 typed wrapper，覆盖 SGEMM、扩展 GEMM、strided batched GEMM 与 LtMatmul。外层持有现有提交许可；库函数返回后，暂停流程仍通过 primary context 同步排空设备工作。局部加载库的解析失败以已加载固定 SONAME 的 RTLD_NOLOAD 查找修复，不进行全局 dlsym 劫持。')
p('真实应用阶段：Native 4/4、全部驻留的 Nixie 4/4 通过。112MiB 预算的 9 轮应用和协议通过，但未命中记录的模型与 Adam 存储，状态迁移归因仍为 INCONCLUSIVE。随后在 100MiB 预算加固定占位任务的独立组中，5 轮完整状态回收与恢复通过，首次严格检查失败另行保留。')
p('上述 5 轮逐一覆盖 LLM 的 76 个参数、训练的 6 个参数及 12 个 CUDA Adam 状态的完整双向搬移。共有 2331 次配对成功复制，其中 1274 次与记录的真实状态相交。所有真实应用 PASS 轮共核验 814,492 次 cuBLAS 调用。正式 4096 步轮的完整 logits、token、全部 4096 个 loss、模型和 Adam hash 与相应 Native 真值一致，最低准确率 97.67%。')
sub('支持边界需要随结果一起保留')
p('这些验证使用经过配置的应用，包括关闭多线程 autograd；不能解释为任意程序无需适配即可透明运行。6 项预期拒绝测试覆盖未启用、设备标量、第二线程、捕获、Graph 和非 primary context。其它 cuBLAS 族、_64、显式 DSO 或静态调用、任意 Driver API、cuDNN、NCCL 等仍可能绕过，未获通用支持结论。')
p('此阶段最少采样空闲显存仍有 5.47GiB，因此证明的是调用覆盖和状态正确性，并非真实物理容量压力。它与后续 5 轮退出修复回归是两组不同实验。')
source('[C1] cuBLAS README、ABI 与解析回退审计、完整状态验证；[W1] 最新环境与源码快照。')

# 4 — fixes and what failure means.
page('4 退出竞态与分层迁移修复')
sub('同步失败的诊断与处理')
p('原始两轮在应用完成后出现同步失败，但旧日志没有具体 CUDA 阶段和错误码。新增诊断在同类复现中捕获 cuDeviceGetCount 枚举阶段返回 CUDA_ERROR_DEINITIALIZED，数值为 4；此时尚未调用 cuCtxSynchronize。该证据定位了退出期间的控制竞态，但不能给旧两轮补填同样的错误码。')
p('修复后，失败保持失败语义，禁止再次进入 CUDA 或提前 Enable。daemon 只有在操作系统确认进程死亡后才能取消该成员，并从迁移授权集合中剔除；存活超时仍失败关闭。后续 5 轮真实应用退出修复回归全部通过，其中自然触发的终止路径另有独立核验。')
sub('迁移取消不再被当作复制成功')
p('驱动关闭码 4 不再自动推论为 AlreadyFreed。未确认静止的迁移保留元数据，并隔离共享内存资源直到 OS 确认死亡。自然退出还覆盖了已提交 D2H 失败后的取消，以及同一死亡进程尚未提交的迁移取消；这些事件均记录零复制、不发布数据就绪。')
table(['修复位置','已处理的问题','仍须保留的限制'],[
 ['HostMem','池记账、buffer 借还单位和长度处理','默认 burst 与研究轮 burst=0 必须区分'],
 ['Storage','部分读写失败时的元数据与空间回收','任意 I/O 故障的完整事务恢复尚未完成'],
 ['SHM readiness','复制成功完成后才发布 ready','失败和取消不能发布可恢复数据'],
 ['死亡候选准入','检查 OS 死亡后取消候选，避免错误开放','新增精确保护分支实测命中仍为 0']
],[1.25,2.6,2.95],10)
p('最终 43 次新监测组尝试的终止审计保留 53 条死亡迁移取消：17 条在 4 个运行中获得独立接受，其中已提交 3 条、未提交 14 条；旧 043343 运行的 36 条仍为终止审计失败。这一计数不能替代全部 GPU 正确性，也不能当作主动 DMA 故障注入。')
p('最终 395 项 CPU 证据与边界测试通过，执行前后 161 个 Python 脚本 hash 一致。CPU 反例和源码审查补充覆盖，但不增加实际 GPU 分支命中次数。')
source('[W2] exit sync audit；[W3] dead owner transfer cancellation 与后端审查；[W4] final phase terminal audit；[W1] final CPU validation。')

# 5 — chart and direct numeric reading.
page('5 相同版本的容量完成时间')
p('新 PERSISTENT_NVML_V2 组使用相同构建、相同监测和完整工作量。每轮两个实际 MNIST 宽 MLP，各执行 64 步、batch128；三个 seed 对分别为 41/42、43/44、45/46。时间包含排队、初始化、显式 hold、评估和完整结果 hash。')
figure(SRC/'analysis/final-capacity-v1/figures-layout-v4/CAPACITY_V2_SUPPORTED/capacity-v2-completion.png',
       '图 1  同版本容量对照。点为独立运行，横线为中位数；拒绝和未测点保持可见。',6.65)
table(['模型宽度','Native FIFO','Native 并发','Temporal','Hybrid'],[
 ['8192','13.503s','12.551s','16.036s','15.413s'],
 ['10240','17.076s','3 次安全拒绝','27.597s','35.188s']
],[1.25,1.38,1.41,1.38,1.38],10)
p('Nixie 12/12 通过正确性与相应协议检查；Native 共 9 次通过、3 次启动前安全拒绝。上述两点均未显示 Nixie 相对 Native FIFO 的完成时间优势，Hybrid 也没有在两点一致优于 Temporal。每格只有 3 次独立运行，属于描述性结果，不作显著性或稳定尾部判断。')
source('[W5] final capacity characterization；CAPACITY_V2_SUPPORTED figure data。250ms 为先前等预算探索选定并固定的参数，不是本组重新求得的最优值。')

# 6 — distinguish capacity from feasibility.
page('6 容量可行性与容量收益的区别')
sub('逻辑预算和物理容量不是同一指标')
p('Native 的实验可用容量按当轮初始物理空闲减去 1GiB 安全余量定义。Nixie 的 4096MiB managed 预算主要覆盖受跟踪的大块 VMM 内存，另有 context、库及其它未管理占用。两者不是相同的物理硬上限；独占峰值之和也只是保守压力代理。')
sub('较大真实状态已经完成分层迁移')
p('035903 的 W12288 双训练 32 步可行性门通过完整数值和迁移验证。两任务真实训练状态约 4.79GiB，观察到 HostMem 与磁盘写入和读回；端到端耗时约 159.333 秒，包含较长评估及 hash 收尾。真实状态量不能用约 7.65GiB 的两个独占峰值之和替代，也不等于已证明整卡物理超额。')
sub('Native 缓存控制削弱了静态拒绝推论')
p('三次 W10240 cache aware Native 控制保留模型、Adam、梯度 hash 和 24 个存储身份，释放约 886MiB 闲置缓存，约 3.368GiB 真实状态可以共同存在，全部计算结果一致。计算安排仍是串行，因此它不是并行吞吐胜利；但足以说明静态准入拒绝与 Nixie 可运行的对比，不能独自证明物理容量收益。')
table(['未完成项目','实际阻塞','本检查点的处理'],[
 ['正式 W12288 高点','多代监测方案超时或读数过期','保留失败，不给性能点或插值'],
 ['三训练任务容量点','高点监测先决条件未通过','3 个计划点未执行，非测得 OOM'],
 ['同优先级 Temporal 混合轮','可用主机 RAM 跌破 1536MiB 门限','启动后安全中止，整轮 FAIL']
],[1.7,2.6,2.5],10)
p('监测保持 3 秒新鲜度上限、GPU 1GiB 与主机 RAM 1.5GiB 下限。最终高点中，NVML 调用本身很快，但父进程后续处理使结果过期；现有日志不能进一步分清 I/O 与调度因素。没有通过放宽门限、使用旧读数或继续高压力重试来补齐矩阵。')
source('[W6] capacity budget semantics、cache capacity results、NVML persistent monitor audit；[W5] 全部分母。')

# 7 — time windows and priority attribution.
page('7 混合负载中的优先级阻塞')
p('24 请求与后来固定的 48 请求组均计算正确，但前台结束后才建立两个完整训练状态，目标压力窗口缺失。延长前台序列同步拉长了后台等待，不能只把原因解释为请求窗口太短。')
figure(SRC/'analysis/phase-readout-final-v2/mixed-lifetimes-attribution-final.png',
       '图 2  蓝色为前台生命周期，深色短线为实际服务；绿色为完整训练状态。仅底部独立归因轮出现有效窗口。',6.65)
p('在 48 请求原优先级轮中，后台一次 20MiB 内存/yield 请求等待约 41.337 秒，直到 interactive 前台退出才获准继续；恢复时日志明确表示容量足够、无需迁移。现有空槽与老化路径不覆盖该低优先级内存/yield 请求，第二后台又必须等待第一后台首步完成才启动。')
p('独立的相同优先级 Hybrid 诊断保持 48 请求和其余配置不变，两个完整训练状态在到达后约 4.890 和 9.673 秒建立，形成 10.617872886 秒共同窗口，期间有 9 个请求的实际服务区间相交。单例支持这一配置阻塞的归因，不构成性能优化成果。')
p('对应 Temporal 诊断因 RAM 低于固定安全线而中止，整组仍 FAIL。原 24 请求 Nixie 组剩余 11 点未执行；48 请求后续 Native12 与 Nixie12 共 24 点保持 BLOCKED_WINDOW_PRECONDITION，不能用新诊断补作完成。')
source('[W7] mixed priority yield attribution；active request state window；[W5] 分组分母。状态存活和 Host 服务交集不证明 GPU 同时执行。')

# 8 — GPU measurements with uncertainty.
page('8 GPU 活动采集与服务器证据')
p('旧 CUPTI 12.8.90 的独立订阅和 profiler 正控失败。隔离使用官方 CUPTI 12.9.79 与 13.3.75 后恢复采集；正式 15 轮统一使用 13.3.75，没有修改驱动或 PyTorch 安装。每种配置 3 轮，每轮 16 个小 kernel，均取得有效身份、时间和数值记录。')
table(['配置','三轮 kernel 区间交集 ms','短进度区间交集'],[
 ['Native 单 stream','0 / 0 / 0','均为 0'],
 ['Native 双 stream','79.368 / 79.338 / 79.332','约 79.3ms，正控成立'],
 ['Native 双进程','17.379 / 64.065 / 46.298','均为 0'],
 ['Nixie 双进程 单许可','0 / 0 / 0','均为 0'],
 ['Nixie 双进程 双许可','1.956 / 18.115 / 75.016','均为 0']
],[2.0,2.8,2.0],10)
sub('活动区间交叠不自动等于同时计算')
p('长 kernel 的 start 与 end 之间可能包含抢占和暂停。两个 kernel 的存续区间交叠，不能证明同一时刻占用不同 SM。短进度样本没有观察到交集，也只能描述当前探针与阈值，不能证明任何时刻均无并行。跨进程仿射时钟拟合的样本内残差不是独立误差上界，严格意义的同时执行结论仍为 UNKNOWN。')
p('独立审计复算 50 份 worker 结果中的 1,853,412 个算术样本，全部通过；早期 emitter 失败保留。这个数字属于采集证据一致性，不是 185 万个独立实验，也不能外推真实 PyTorch 应用吞吐。')
sub('MPS 与服务器 checkpoint1 单独处理')
p('当前 WSL 的隔离 MPS 最小启动未建立有效 server/client，control 返回 33。成功 Native cuInit 也出现相同 loader 信息，因此不能据该信息断定 MPS 失败根因，或泛化为所有 WSL 不支持。')
p('服务器 checkpoint1 是此前用户粘贴的 RTX 5090 Native 加 MPS 探针记录：两类 kernel 各 6 条，区间交集约 82.448ms。本轮只继承和核对这份历史证据，没有新连接服务器，也未取得完整原始报告或验证 Nixie 加 MPS。')
source('[W8] overlap results、CUPTI isolation 与 MPS feasibility；[S1] server checkpoint1 inheritance。')

# 9 — baseline and literature.
page('9 强基线与相关工作的边界')
p('当前候选问题是：缺少框架重算语义的有状态 CUDA 应用，在动态回收与恢复时是否让无关前台承受了可避免的代价。已有修复建立了研究基础，但“透明、Hybrid、在途保护”本身不足以形成新颖性。')
table(['基线','实际状态','仍缺的关键证据'],[
 ['B0 独占与 B1 Native','已运行独占、FIFO、低压力并发及缓存控制','更高压力的同条件完整比较'],
 ['B2 原版 Nixie','固定 HEAD 构建被 variadic open ABI 阻塞','不能以当前修复版冒充原版'],
 ['B3 Temporal 与 B6 Hybrid','完成两宽度对照及公平预算调参','混合负载完整公平组和后台进展约束'],
 ['B4 与 B5 的 MPS 组合','当前栈未建立有效 MPS','server/client 与 VMM\n同步及迁移组合验证'],
 ['B5 直接只暂停 victim','协议尚未建立','共享依赖集合、状态机和独立检查器'],
 ['B7 TGS 与 UVM','平台与原 artifact 前提不足','managed 属性不等于需求分页可用']
],[1.7,2.45,2.65],9.8)
sub('最接近工作的审计含义')
p('已有七项逐章审计覆盖 Nixie、Valve、MOLT、BLESS、Prism、LithOS 和 TGS。Nixie 已有透明分层迁移；Valve 涉及细粒度回收及框架恢复语义；MOLT 涉及在途保护、训练进度和 dispatch throttling；Prism 依赖模型及 KV 语义。新的差异必须说明哪些语义不可获得、由此增加了什么约束，以及简单组合为什么不足。')
p('Quilt 精确期刊全文仍有来源阻塞；同题 PAGRUS 博士论文补充了峰值感知准入、共享张量池与编译器事件机制，但不能冒充已核实的期刊同一版本。未知之处继续标 UNKNOWN，“未提及”不能写成“不支持”。')
p('设备属性记录 managedMemory=1、concurrentManagedAccess=0、pageableMemoryAccess=0、VMM=1。VMM 支持不能替代 UVM 需求分页条件。直接只暂停 victim 也不能靠删除现有全组保护来获得 PASS；它是未完成的强基线，而不只是少了一张 5090。')
source('[W9] plan coverage、research decision、Quilt recheck；[H4] 相关工作机制矩阵。本文继承该文献审计，不宣称此次重新获取了所有全文。')

# 10 — decision and future work.
page('10 研究判断与后续推进顺序')
table(['阶段','检查点判断','下一步含义'],[
 ['G0 版本与环境','固定版本与证据可定位','接续前复核连接、源码、二进制与配置'],
 ['G1 执行与归因','工具恢复、归因与退出修复已有结果','不继续宣称未经证明的 SM 并行'],
 ['G2 应用与文献','受支持应用正确性通过；部分文献来源受阻','保留显式支持范围和来源缺项'],
 ['G3 容量与强基线','局部完成，关键高点与混合对照仍受阻','保留失败与未执行分母'],
 ['G4 研究差异','INCONCLUSIVE','证据不足，不作 GO 或科学 NO GO'],
 ['G5 新机制','尚未进入','等待可重复缺口与正确性范围成立']
],[1.3,2.6,2.9],10)
sub('先解除测量和资源前提')
p('后续可以首先离线改进监测记录路径，并验证查询新鲜度、日志 I/O、取消与进程清理。新的监测实现必须使用独立版本和 cohort，保持现有安全门限，不把历史高点改成通过。Temporal 的主机内存中止还需要可靠的资源归因或额外可用内存，不能单靠延长时间解决。')
sub('再建立完整的混合负载比较')
p('优先级是必须显式控制的变量。新方案应预先冻结到达轨迹、工作量、优先级、完整状态窗口、后台最低进展要求和停止条件，并为 Native、Temporal、Hybrid 建立匹配的对照。相同优先级单例仅提供设计依据；旧 24 和 48 请求失败组保持原样，不以挑选成功轮替代完整组。')
sub('强基线和一个候选机制按条件推进')
p('如使用原生 Linux 或 RTX 5090，应先取得实际连接和资源授权，校验单 stream 与双 stream 正负控，再验证 MPS 客户端身份及 Nixie 组合。硬件更换不会自动解决选择性暂停依赖、UVM 前提或研究新颖性。')
p('进入 G5 的最低依据是：真实混合应用存在可重复的剩余缺口；简单强基线不能消除；候选机制具有可审查的正确性范围和端到端改善路径。随后只验证一个必要机制及其消融，再用第二种负载或压力条件复核。此处列的是后续条件，不是已经运行的实验。')
source('[W9] 最新研究判断与计划覆盖；配套 Work Markdown 提供具体只读检查入口、配置合同和停止规则。')

# 11 — archive contract and human reading path.
page('11 检查点证据与接续方式')
sub('交付材料各自承担什么作用')
table(['材料','用途'],[
 ['本 Word 报告','解释研究进展、关键结果、局限与后续判断'],
 ['Work Markdown 交接报告','完整路径、构建身份、实验配置、失败索引与接续规则'],
 ['evidence/key','便于直接查看的关键表格、审计、代表性原始日志和图'],
 ['evidence/archives','原样保留既有阶段归档，覆盖完整原始证据'],
 ['metadata 与封存记录','来源映射、文件 hash、清单及新检查点完整性核验']
],[1.9,4.9],10)
p('归档组成按实物区分：6 个顶层 evidence ZIP，外加 concurrent 目录中的 1 个早期历史 ZIP。早期 ZIP 没有同级旧 seal，不能冒称已通过历史封存；本检查点会记录其当前 SHA256 和压缩完整性。旧包不重新编辑或重压缩内部成员。')
p('最新 WSL 完整包为 631,421,877 字节，包含 35,482 个成员，原封存已逐成员核验 SHA256 和 CRC，旧 cuBLAS 包保持不变。最新包 SHA256 为：')
par=p('7d832f46aa407aa24ca843c34fadd9c890\nef53009eb92a849c0a833090faaab5',style='Source')
sub('从一个结论追到原始记录')
p('由报告进入 group 的 design、summary、completion 和固定验证报告，再核对 run 的 metadata、任务日志、退出码、daemon trace 与资源采样。计算正确、独立验证通过、整组通过是不同层次；混合窗口不足时，计算 PASS 不能使整组通过。')
p('最新容量聚合为 16 个明确分组、128 个容量/混合/cache 运行目录；证据索引覆盖 263 个目录。另一个相位审计只覆盖 8 个新监测组的 43 次尝试，其中 33 个实际成功点合格、3 个安全拒绝无时长。这些分母属于不同索引，不能相加为独立实验总数。')
sub('主要来源代号')
table(['代号','对应阶段或文件'],[
 ['H1 至 H4','concurrent、Research A B、Hybrid v3、gap checkpoint2 各阶段 README 与原始表'],
 ['C1','cuBLAS 阶段 README、ABI 审计与完整状态验证'],
 ['W1 至 W4','最新 WSL README、退出/迁移审计、final phase terminal audit'],
 ['W5 至 W9','容量结果、预算/监测、优先级归因、GPU活动、计划与研究判断'],
 ['S1 与 E1','服务器 checkpoint1 继承记录、archive inventory 与 seal']
],[1.4,5.4],9.5)
p('封存时普通 daemon 已恢复，客户端为 0；实验开关关闭。历史 PID 只用于取证，接续时不可复用来清理进程。仓库与原封存包保留现状；下一次实验应使用新目录、新版本与新清单。')

doc.save(OUT)
receipt={'output':str(OUT),'paragraphs':len(doc.paragraphs),'tables':len(doc.tables),
         'inline_figures':len(doc.inline_shapes),'expected_sections':11,
         'font':FONT,'page_inches':[8.5,11],
         'reference_document':r'D:\wsy\Documents\PAPERS\Nixie\new_Astra_ver\Nixie_后续研究方向计划书.docx'}
(ROOT/'qa').mkdir(exist_ok=True)
(ROOT/'qa'/'human-build.json').write_text(json.dumps(receipt,ensure_ascii=False,indent=2),encoding='utf-8')
print(json.dumps(receipt,ensure_ascii=False))

"""Record final identity/structure checks and completed human visual review."""
from pathlib import Path
import hashlib
import json
import re
from PIL import Image, ImageChops
from pypdf import PdfReader
from docx import Document
from docx.oxml.ns import qn

ROOT = Path(__file__).resolve().parents[1]
docx = ROOT/'reports/Nixie_研究进展_Checkpoint_20261024.docx'
md = ROOT/'reports/Nixie_Work_Checkpoint_20261024.md'
pdf = ROOT/'qa/word-render-v6/human-report.pdf'
sha = lambda p: hashlib.sha256(p.read_bytes()).hexdigest()
assert sha(md) == '65fc19722f7da4e67f38c8f42581d5bdbc0bf50a2300d072be96bf28a928be3a'
assert sha(docx) == '87dc118da0b902aa4917adc35892ae32c1fe193f792e20e035d2f2580d0695c1'
pages = PdfReader(pdf).pages
assert len(pages) == 11 and all(len(p.extract_text()) > 100 for p in pages)
d = Document(docx)
assert len(d.inline_shapes) == 2 and len(d.tables) == 11
for name in ['Title','Heading 1','Heading 2']:
    s = d.styles[name]
    assert str(s.font.color.rgb) == '000000'
    assert not s.element.xpath('.//w:pBdr')
for p in d.paragraphs:
    if p._p.xpath('.//w:drawing'):
        assert p.paragraph_format.line_spacing == 1.0
links = []
for path in [md, ROOT/'START_HERE.md']:
    for target in re.findall(r'\]\(([^)]+)\)', path.read_text(encoding='utf-8')):
        if '://' in target or target.startswith('#'):
            continue
        dest = (path.parent / target.split('#')[0]).resolve()
        assert dest.exists(), (path, target)
        links.append({'document': path.relative_to(ROOT).as_posix(), 'target': target, 'exists': True})
same_pages = []
for i in range(1,12):
    a = Image.open(ROOT/f'qa/word-render-v5/page-{i:02}.png').convert('RGB')
    b = Image.open(ROOT/f'qa/word-render-v6/page-{i:02}.png').convert('RGB')
    if a.size == b.size and ImageChops.difference(a,b).getbbox() is None:
        same_pages.append(i)
assert same_pages == [1,2,3,4,6,8,9,10,11]
receipt = {'status':'PASS', 'docx_sha256':sha(docx), 'md_sha256':sha(md),
           'internal_pdf_sha256':sha(pdf), 'pages':11, 'tables':11, 'scientific_figures':2,
           'renderer':'Microsoft Word 16.0 read-only COM export',
           'canonical_renderer_fallback_reason':'Bundled Windows runtime has no soffice.exe; failure log preserved. No desktop LibreOffice used.',
           'visual_review':{'status':'PASS',
               'root_inspected':[1,2,3,5,7,11],
               'independent_agent_inspected':[4,6,8,9,10],
               'v5_v6_identical_pixels':same_pages,
               'findings':'All 11 final pages reviewed. Figures fully visible, no clipped text, missing glyphs, overlapping elements, blank pages or table overflow. Small orphan-character lines on pages 9/10 fixed. Inline figures on 5/7 fixed and visually rechecked.'},
           'relative_links':links,
           'render_pages_internal_only':True,
           'scope':'Report document QA and integrity only; no new GPU or scientific re-execution.'}
(ROOT/'qa/document-final-qa.json').write_text(json.dumps(receipt, ensure_ascii=False, indent=2),encoding='utf-8')
print(json.dumps({k:receipt[k] for k in ['status','docx_sha256','md_sha256','pages','tables','scientific_figures']},ensure_ascii=False))

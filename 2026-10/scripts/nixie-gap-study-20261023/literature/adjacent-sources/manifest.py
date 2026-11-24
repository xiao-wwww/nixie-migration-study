import pathlib,hashlib,json,datetime,re
root=pathlib.Path('/mnt/c/Users/wsy/.codex/.chatgpt-projects/g-p-6ac77216a6748191a1366b0ecbff35d8/artifacts/nixie-gap-study-20261023/literature')
s=root/'adjacent-sources'
rows=[]
for p in sorted(s.iterdir()):
 if p.is_file() and p.name!='audit-manifest.json':
  b=p.read_bytes();rows.append({'file':p.name,'bytes':len(b),'sha256':hashlib.sha256(b).hexdigest()})
obj={'schema_version':1,'audit_date':'2026-10-23','timezone':'Asia/Shanghai','created_utc':datetime.datetime.now(datetime.timezone.utc).isoformat(),'evidence_level':{'BLESS':'FULLTEXT_SECTIONS_READ','LithOS':'FULLTEXT_SECTIONS_READ','Prism':'FULLTEXT_SECTIONS_READ_v3_2026-06-10','TGS':'FULLTEXT_SECTIONS_READ','Quilt':'PARTIAL_PRIMARY_TEXT_FULL_PAPER_HTTP403'},'tgs_retry':{'method':'Windows Invoke-WebRequest','source':'https://www.usenix.org/system/files/nsdi23-wu.pdf','sha256':hashlib.sha256((s/'tgs.pdf').read_bytes()).hexdigest(),'extractor':'WSL pdftotext -layout','rc':0},'files':rows}
(s/'audit-manifest.json').write_text(json.dumps(obj,indent=2))
txt=(root/'adjacent-five.md').read_text(encoding='utf-8-sig')
for title,chunk in zip(re.findall(r'^## (.+)',txt,re.M),re.split(r'^## .+',txt,flags=re.M)[1:]):
 if '|' in chunk:
  table='\n'.join(x for x in chunk.splitlines() if x.startswith('|'))
  print(title,'table_words',len(re.findall(r"[A-Za-z0-9]+(?:[-/↔.+][A-Za-z0-9]+)*",table)))
print('final_source_files',len(rows))

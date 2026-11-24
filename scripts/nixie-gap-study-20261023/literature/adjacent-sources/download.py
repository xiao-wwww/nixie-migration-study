import urllib.request,pathlib,subprocess,json,hashlib,datetime
root=pathlib.Path('/mnt/c/Users/wsy/.codex/.chatgpt-projects/g-p-6ac77216a6748191a1366b0ecbff35d8/artifacts/nixie-gap-study-20261023/literature/adjacent-sources')
sources={'bless':'https://jamesthez.github.io/files/bless-eurosys25.pdf','lithos':'https://www.pdl.cmu.edu/PDL-FTP/BigLearning/lithos_sosp25.pdf','prism-v3':'https://arxiv.org/pdf/2505.04021v3','tgs':'https://www.usenix.org/system/files/nsdi23-wu.pdf'}
rows=[]
for name,url in sources.items():
 try:
  data=urllib.request.urlopen(url,timeout=40).read(); path=root/(name+'.pdf');path.write_bytes(data)
  x=subprocess.run(['pdftotext','-layout',str(path),str(root/(name+'.txt'))],capture_output=True,text=True)
  rows.append({'name':name,'url':url,'sha256':hashlib.sha256(data).hexdigest(),'bytes':len(data),'pdftotext_rc':x.returncode,'utc':datetime.datetime.now(datetime.timezone.utc).isoformat()})
 except Exception as e:rows.append({'name':name,'url':url,'error':str(e)})
(root/'download-index.json').write_text(json.dumps(rows,indent=2));print(json.dumps(rows,indent=2))

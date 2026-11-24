import pathlib,urllib.request,json,hashlib,datetime,concurrent.futures
root=pathlib.Path(__file__).parent
urls={'tgs-readme':'https://raw.githubusercontent.com/pkusys/TGS/main/README.md','tgs-head':'https://api.github.com/repos/pkusys/TGS/commits/main','kvcached-readme':'https://raw.githubusercontent.com/ovg-project/kvcached/main/README.md','kvcached-head':'https://api.github.com/repos/ovg-project/kvcached/commits/main','quilt-publisher':'https://www.sciencedirect.com/science/article/pii/S1383762126000147','quilt-institution':'https://yonsei.elsevierpure.com/en/publications/peak-memory-aware-partitioning-and-scheduling-for-multi-tenant-dn/','lithos-author-blog':'https://www.cs.cmu.edu/~csd-phd-blog/2025/lithos/'}
def one(kv):
 name,url=kv
 r={'name':name,'url':url,'utc':datetime.datetime.now(datetime.timezone.utc).isoformat()}
 try:
  data=urllib.request.urlopen(urllib.request.Request(url,headers={'User-Agent':'Nixie-literature-audit/1.0'}),timeout=20).read();(root/(name+'.raw')).write_bytes(data);r.update(bytes=len(data),sha256=hashlib.sha256(data).hexdigest())
  if name.endswith('head'):r['commit_sha']=json.loads(data)['sha']
 except Exception as e:r['error']=str(e)
 return r
with concurrent.futures.ThreadPoolExecutor(max_workers=5) as ex:rows=list(ex.map(one,urls.items()))
(root/'web-capture-index.json').write_text(json.dumps(rows,indent=2));print(json.dumps(rows,indent=2))

"""Root-only final packaging after experiment and review files are frozen."""
import hashlib,json,os,shutil,time,zipfile
from pathlib import Path
import launcher as h

def digest(path):
    value=hashlib.sha256()
    with Path(path).open('rb') as stream:
        for block in iter(lambda:stream.read(8*1024*1024),b''):value.update(block)
    return value.hexdigest()

def excluded(relative):
    return '__pycache__' in relative.parts or (relative.parts[0]=='baseline-original' and 'target' in relative.parts)

if __name__=='__main__':
    # No daemon mutation here. Final-state audit is a required prior input.
    state=json.loads((h.MIRROR/'final-state.json').read_text())
    assert state['status']=='PASS' and state['client_count']==0
    archive=h.MIRROR.parent/(h.MIRROR.name+'-evidence.zip')
    seal=h.MIRROR.parent/(h.MIRROR.name+'-seal.json')
    assert not archive.exists() and not seal.exists(),'Never overwrite a sealed evidence package'
    old=h.MIRROR.parent/'nixie-cublas-20261024-evidence.zip'
    expected='31b36eaa59f9b4d4e3bef95ec77e5ee19bf66e6f412db92a3344f55beaab8e0a'
    assert digest(old)==expected,'Earlier immutable archive changed'
    print('OLD_SEAL_UNCHANGED',flush=True)
    copied=0;omitted=[];path_mappings=[];preserved_mirror_versions=[]
    for path in sorted(h.ROOT.rglob('*')):
        if not path.is_file():continue
        relative=path.relative_to(h.ROOT)
        if excluded(relative):
            omitted.append(dict(path=str(relative),bytes=path.stat().st_size));continue
        dest=h.MIRROR/relative
        if relative==Path('scripts') and dest.is_dir():
            # A documented earlier copy mistake left a plain test-source file
            # at canonical/scripts. Preserve those bytes without overwriting
            # the actual executable scripts directory in the Windows mirror.
            dest=h.MIRROR/'packaging-preserved-canonical'/'scripts.raw-file'
            path_mappings.append(dict(canonical_path=str(relative),archive_path=str(dest.relative_to(h.MIRROR)),
                bytes=path.stat().st_size,sha256=digest(path),
                reason='Preserve documented canonical file/directory collision; original remains unchanged'))
        dest.parent.mkdir(parents=True,exist_ok=True)
        canonical_hash=digest(path)
        if dest.exists() and canonical_hash!=digest(dest):
            preserved=h.MIRROR/'packaging-preserved-mirror'/dest.relative_to(h.MIRROR)
            preserved.parent.mkdir(parents=True,exist_ok=True)
            assert not preserved.exists(),'Never overwrite a preserved mirror version'
            mirror_hash=digest(dest);shutil.copy2(dest,preserved)
            assert digest(preserved)==mirror_hash
            preserved_mirror_versions.append(dict(path=str(dest.relative_to(h.MIRROR)),
                preserved_path=str(preserved.relative_to(h.MIRROR)),mirror_sha256=mirror_hash,
                canonical_sha256=canonical_hash,reason='Both byte versions retained; canonical raw snapshot copied to primary path'))
        if not dest.exists() or canonical_hash!=digest(dest):shutil.copy2(path,dest)
        assert digest(dest)==canonical_hash,'Canonical source changed while copying: '+str(relative)
        copied+=1
    h.save_json(h.MIRROR/'packaging-exclusions.json',dict(
        scope='Only Python bytecode caches and original-baseline Cargo build target cache excluded; original source/build commands/failure logs retained.',
        canonical_excluded=omitted,canonical_files_checked=copied,canonical_path_mappings=path_mappings,
        preserved_mirror_versions=preserved_mirror_versions,
        previous_archive_sha256=expected))
    manifest=h.MIRROR/'evidence-file-manifest.json'
    rows=[]
    for path in sorted(h.MIRROR.rglob('*')):
        if not path.is_file() or path==manifest:continue
        relative=path.relative_to(h.MIRROR)
        if excluded(relative):continue
        rows.append(dict(path=str(relative),bytes=path.stat().st_size,sha256=digest(path)))
    h.save_json(manifest,dict(schema='sha256-file-manifest-v1',created_unix_ns=time.time_ns(),
        files=rows,total_bytes=sum(r['bytes'] for r in rows),
        scope='All packaged files except this manifest; archive seal records manifest SHA256. Raw successful, failed and refused attempts retained.'))
    manifest_hash=digest(manifest)
    print('MANIFEST_FILES '+str(len(rows)),flush=True)
    with zipfile.ZipFile(archive,'x',compression=zipfile.ZIP_DEFLATED,compresslevel=6,allowZip64=True) as output:
        for row in rows:output.write(h.MIRROR/row['path'],h.MIRROR.name+'/'+row['path'])
        output.write(manifest,h.MIRROR.name+'/'+manifest.name)
    with zipfile.ZipFile(archive) as check:
        assert check.testzip() is None,'Archive CRC check failed'
        assert len(check.infolist())==len(rows)+1
        expected_members={h.MIRROR.name+'/'+row['path'] for row in rows}|{h.MIRROR.name+'/'+manifest.name}
        assert set(check.namelist())==expected_members,'Archive member set differs from manifest'
        assert hashlib.sha256(check.read(h.MIRROR.name+'/'+manifest.name)).hexdigest()==manifest_hash,'Archived manifest changed'
        for row in rows:
            member=h.MIRROR.name+'/'+row['path'];value=hashlib.sha256()
            with check.open(member) as stream:
                for block in iter(lambda:stream.read(8*1024*1024),b''):value.update(block)
            assert value.hexdigest()==row['sha256'],member
    assert digest(manifest)==manifest_hash,'On-disk manifest changed during seal'
    record=dict(status='SEALED',created_unix_ns=time.time_ns(),archive=str(archive),
        archive_bytes=archive.stat().st_size,archive_sha256=digest(archive),
        manifest_sha256=manifest_hash,packaged_files=len(rows)+1,
        verified_zip_crc=True,verified_every_member_sha256=True,
        previous_cublas_archive_unchanged=True,previous_cublas_archive_sha256=expected)
    with seal.open('x') as stream:json.dump(record,stream,indent=2)
    print(json.dumps(record,indent=2),flush=True)

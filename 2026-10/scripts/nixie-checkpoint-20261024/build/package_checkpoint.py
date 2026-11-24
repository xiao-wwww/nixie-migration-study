"""Create a new immutable outer ZIP; preserve all prior archives byte for byte."""
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
from zipfile import ZipFile, ZIP_DEFLATED, ZIP_STORED
from verify_checkpoint import digest_stream, verify

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT.parent / 'nixie-checkpoint-20261024-package.zip'
SEAL = ROOT.parent / 'nixie-checkpoint-20261024-seal.json'
MANIFEST = ROOT / 'CHECKPOINT_MANIFEST.json'


def sha_file(path):
    with path.open('rb') as stream:
        return digest_stream(stream)[0]


def main():
    assert not OUT.exists() and not SEAL.exists() and not MANIFEST.exists(), 'Do not overwrite a checkpoint'
    inventory = json.loads((ROOT/'metadata/archive-inventory.json').read_text(encoding='utf-8-sig'))
    files = {}
    for relative in ['START_HERE.md', 'evidence/EVIDENCE_GUIDE.md']:
        files[relative] = ROOT/relative
    for dirname in ['reports', 'evidence/key', 'metadata', 'build']:
        for path in (ROOT/dirname).rglob('*'):
            if path.is_file() and '__pycache__' not in path.parts:
                files[path.relative_to(ROOT).as_posix()] = path
    # QA render PDFs and PNGs are internal and intentionally not delivered.
    for path in (ROOT/'qa').iterdir():
        if path.is_file() and path.suffix in {'.md', '.json', '.txt', '.py', '.log'}:
            files[path.relative_to(ROOT).as_posix()] = path
    originals = []
    for row in inventory['archives']:
        path = Path(row['source_absolute'])
        assert path.stat().st_size == row['bytes'] and sha_file(path) == row['sha256'], path
        files[row['archive_member']] = path
        originals.append({'path': str(path), 'size': path.stat().st_size,
                          'mtime_ns': path.stat().st_mtime_ns, 'sha256': row['sha256']})
        if row.get('seal_source_absolute'):
            seal = Path(row['seal_source_absolute'])
            assert sha_file(seal) == row['seal_sha256'], seal
            files[row['seal_archive_member']] = seal
    members = []
    before = {}
    for name, path in sorted(files.items()):
        stat = path.stat()
        before[name] = (stat.st_size, stat.st_mtime_ns)
        members.append({'path': name, 'bytes': stat.st_size, 'sha256': sha_file(path)})
    manifest = {'schema': 'nixie-checkpoint-manifest-v1',
                'created_utc': datetime.now(timezone.utc).isoformat(),
                'scope': 'Historical evidence consolidation only; no new GPU experiments',
                'excluded': ['This manifest (hash held in external seal)',
                             'External whole-archive seal (avoids self-reference)',
                             'Internal Word rendering PDFs and page PNGs'],
                'payload_files': len(members),
                'payload_uncompressed_bytes': sum(r['bytes'] for r in members),
                'members': members}
    raw = json.dumps(manifest, ensure_ascii=False, indent=2).encode('utf-8')
    with MANIFEST.open('xb') as f:
        f.write(raw)
    with ZipFile(OUT, 'x', compression=ZIP_DEFLATED, compresslevel=6, allowZip64=True) as z:
        for name, path in sorted(files.items()):
            method = ZIP_STORED if name.startswith('evidence/archives/') and path.suffix == '.zip' else ZIP_DEFLATED
            z.write(path, arcname=name, compress_type=method)
        z.writestr('CHECKPOINT_MANIFEST.json', raw)
    for name, path in files.items():
        stat = path.stat()
        assert before[name] == (stat.st_size, stat.st_mtime_ns), f'Changed during package: {name}'
    result = verify(OUT)
    for row in originals:
        path = Path(row['path'])
        assert sha_file(path) == row['sha256'], path
        assert (path.stat().st_size, path.stat().st_mtime_ns) == (row['size'], row['mtime_ns']), path
    result.update({'sealed_utc': datetime.now(timezone.utc).isoformat(),
                   'original_archives_preserved': True, 'original_archive_count': len(originals),
                   'original_archive_bytes': inventory['total_archive_bytes'],
                   'selected_evidence_files': 613, 'selected_evidence_bytes': 83724693,
                   'reports': [r for r in members if r['path'].startswith('reports/')],
                   'no_new_gpu_experiments': True})
    with SEAL.open('x', encoding='utf-8') as f:
        json.dump(result, f, ensure_ascii=False, indent=2)
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == '__main__':
    main()

"""Read-only verification of every member of a Nixie checkpoint ZIP."""
import hashlib
import json
import sys
from pathlib import Path, PurePosixPath
from zipfile import ZipFile


def digest_stream(stream):
    h = hashlib.sha256()
    size = 0
    while chunk := stream.read(4 * 1024 * 1024):
        h.update(chunk)
        size += len(chunk)
    return h.hexdigest(), size


def verify(archive):
    with ZipFile(archive) as z:
        names = z.namelist()
        assert len(names) == len(set(names)), 'Duplicate member names'
        raw = z.read('CHECKPOINT_MANIFEST.json')
        manifest = json.loads(raw)
        members = manifest['members']
        expected = {x['path'] for x in members}
        assert len(expected) == len(members), 'Duplicate manifest paths'
        assert set(names) == expected | {'CHECKPOINT_MANIFEST.json'}, 'Member set mismatch'
        total = 0
        for row in members:
            name = row['path']
            path = PurePosixPath(name)
            assert not path.is_absolute() and '..' not in path.parts and '\\' not in name
            with z.open(name) as stream:
                sha, size = digest_stream(stream)
            # Reading every member to EOF also checks its ZIP CRC.
            assert sha == row['sha256'] and size == row['bytes'], name
            total += size
    with Path(archive).open('rb') as stream:
        archive_sha, archive_bytes = digest_stream(stream)
    return {'status': 'PASS', 'archive': str(Path(archive).resolve()),
            'archive_sha256': archive_sha, 'archive_bytes': archive_bytes,
            'manifest_sha256': hashlib.sha256(raw).hexdigest(),
            'members_including_manifest': len(names), 'verified_payload_files': len(members),
            'payload_uncompressed_bytes': total, 'exact_member_set': True,
            'all_member_sha256': True, 'all_member_crc': True, 'duplicate_names': False}


if __name__ == '__main__':
    if len(sys.argv) != 2:
        raise SystemExit('Usage: python verify_checkpoint.py checkpoint-package.zip')
    print(json.dumps(verify(sys.argv[1]), ensure_ascii=False, indent=2))

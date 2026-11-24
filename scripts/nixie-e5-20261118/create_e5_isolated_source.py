"""Create the explicitly authorized E5 worktree, retaining every inherited file byte."""
import hashlib
import json
import shutil
import subprocess
import sys
from pathlib import Path

SOURCE = Path('/home/biubiu/nixie-experiments/e2e4-isolated-source-20261118-01')
TARGET = Path('/home/biubiu/nixie-experiments/e5-isolated-source-20261118-01')


def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def main():
    if not sys.platform.startswith('linux'):
        raise SystemExit('Linux only; this script does not launch WSL')
    if TARGET.exists() or TARGET.parent.resolve() != Path('/home/biubiu/nixie-experiments') or SOURCE == TARGET:
        raise SystemExit('Expected an absent, separately named E5 target')
    def git(*args):
        return subprocess.check_output(['git', '-C', str(SOURCE), *args])
    head = git('rev-parse', 'HEAD').decode().strip()
    diff = git('diff', '--binary')
    names = [value.decode() for value in git('ls-files', '--cached', '--others', '--exclude-standard', '-z').split(b'\0') if value]
    files = {}
    for name in names:
        path = SOURCE / name
        if Path(name).is_absolute() or '..' in Path(name).parts or not path.is_file():
            raise RuntimeError(f'Unexpected inherited file: {name}')
        files[name] = dict(sha256=sha(path), bytes=path.stat().st_size)
    original_binaries = {name: sha(SOURCE / 'target/release' / name) for name in ('nixie', 'libnixiesidecar.so')}
    subprocess.run(['git', '-C', str(SOURCE), 'worktree', 'add', '--detach', str(TARGET), head], check=True)
    for name in names:
        destination = TARGET / name
        destination.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(SOURCE / name, destination)
        if sha(destination) != files[name]['sha256']:
            raise RuntimeError(f'Copied file digest mismatch: {name}')
    if git('diff', '--binary') != diff or any(sha(SOURCE / name) != metadata['sha256'] for name, metadata in files.items()):
        raise RuntimeError('Inherited E3/E4 source changed during copy')
    if any(sha(SOURCE / 'target/release' / name) != digest for name, digest in original_binaries.items()):
        raise RuntimeError('Inherited E3/E4 binary changed during copy')
    receipt = dict(schema='e5-inherited-source-v1', status='PASS', source_root=str(SOURCE), target_root=str(TARGET),
                   inherited_head=head, inherited_tracked_unstaged_diff_sha256=hashlib.sha256(diff).hexdigest(),
                   files=files, source_binary_sha256=original_binaries,
                   target_binary_status='NOT_COPIED_OR_BUILT', old_source_files_and_binary_unchanged=True,
                   scope='All git-listed tracked and nonignored untracked source files were copied and hashed. Ignored build artifacts were not copied; original worktree bytes were not changed.')
    (TARGET / 'e5-inherited-source-manifest.json').write_text(json.dumps(receipt, indent=2)+'\n')
    output = Path(__file__).resolve().parent / 'inherited-source-manifest.json'
    with output.open('x', encoding='utf-8') as stream:
        json.dump(receipt, stream, indent=2)
        stream.write('\n')
    print(json.dumps(dict(status='PASS', target=str(TARGET), files=len(files), receipt=str(output))))


if __name__ == '__main__':
    main()

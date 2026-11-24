"""Final read-only Linux source/binary and scoped process snapshot audit.

Run only after experiments and plotting have ended. This script never starts
WSL, CUDA, NVML, an experimental process, or a cleanup/kill command. It reads
files and /proc, invokes read-only git commands, and exclusively creates one
new report. Untracked source bytes lack a build-time baseline and are not
claimed unchanged.
"""
import argparse
import datetime
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import time


def load(path):
    return json.loads(Path(path).read_text(encoding='utf-8-sig'))


def sha(path):
    digest = hashlib.sha256()
    with Path(path).open('rb') as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b''):
            digest.update(chunk)
    return digest.hexdigest()


def utc_now():
    return datetime.datetime.now(datetime.timezone.utc).isoformat()


def under(path, root):
    try:
        Path(path).relative_to(root)
        return True
    except ValueError:
        return False


def proc_identity(pid):
    # /proc/stat comm may contain spaces or parentheses; fields after the last
    # closing parenthesis start at field 3. starttime is field 22.
    raw = Path(f'/proc/{pid}/stat').read_text()
    tail = raw.rsplit(')', 1)[1].strip().split()
    return dict(pid=pid, state=tail[0], ppid=int(tail[1]), starttime_ticks=int(tail[19]))


def clean_deleted(path):
    suffix = ' (deleted)'
    return path[:-len(suffix)] if path.endswith(suffix) else path


def match_process(exe, argv, mapped_libraries, binary, library, case_roots):
    """Pure exact-path matcher; never matches a command merely quoting a path."""
    reasons = []
    if clean_deleted(exe) == binary:
        reasons.append('executable_is_isolated_nixie')
    if argv and clean_deleted(argv[0]) == binary:
        reasons.append('argv0_is_isolated_nixie')
    if library in mapped_libraries:
        reasons.append('loaded_isolated_sidecar')
    roots = sorted({argv[index + 1] for index, item in enumerate(argv[:-1])
                    if item == '--root' and argv[index + 1] in case_roots})
    if roots:
        reasons.append('exact_known_case_root_argument')
    return reasons, roots


def process_snapshot(binary, library, case_roots):
    started = utc_now()
    own_pid, own_uid = os.getpid(), os.geteuid()
    matches, errors, inaccessible_other_uid, vanished = [], [], [], []
    scanned = 0
    for directory in sorted(Path('/proc').iterdir(), key=lambda item: item.name):
        if not directory.name.isdecimal() or int(directory.name) == own_pid:
            continue
        pid = int(directory.name)
        try:
            uid = directory.stat().st_uid
            before = proc_identity(pid)
            argv = [part.decode('utf-8', 'surrogateescape') for part in (directory / 'cmdline').read_bytes().split(b'\0') if part]
            exe = ''
            try:
                exe = os.readlink(directory / 'exe')
            except PermissionError:
                if uid == own_uid:
                    errors.append(dict(pid=pid, stage='exe', error='PermissionError'))
            except FileNotFoundError:
                # Kernel threads and zombies can have no executable link.
                pass
            mapped = set()
            try:
                with (directory / 'maps').open(encoding='utf-8', errors='surrogateescape') as stream:
                    for line in stream:
                        fields = line.rstrip('\n').split(None, 5)
                        if len(fields) == 6 and clean_deleted(fields[5]) == library:
                            mapped.add(library)
            except PermissionError:
                if uid == own_uid:
                    errors.append(dict(pid=pid, stage='maps', error='PermissionError'))
                else:
                    inaccessible_other_uid.append(dict(pid=pid, uid=uid, stage='maps'))
            after = proc_identity(pid)
            if before['starttime_ticks'] != after['starttime_ticks']:
                errors.append(dict(pid=pid, stage='identity', error='PID reused during read'))
                continue
            scanned += 1
            reasons, roots = match_process(exe, argv, mapped, binary, library, case_roots)
            if reasons:
                matches.append(dict(**after, uid=uid, exe=exe, argv=argv,
                                    known_case_roots=roots, match_reasons=reasons))
        except (FileNotFoundError, ProcessLookupError):
            vanished.append(pid)
        except PermissionError:
            try:
                same_uid = directory.stat().st_uid == own_uid
            except FileNotFoundError:
                vanished.append(pid)
                continue
            if same_uid:
                errors.append(dict(pid=pid, stage='process_identity_or_cmdline', error='PermissionError'))
            else:
                inaccessible_other_uid.append(dict(pid=pid, stage='process_identity_or_cmdline'))
        except (OSError, ValueError, IndexError) as exc:
            errors.append(dict(pid=pid, stage='process_snapshot', error=f'{type(exc).__name__}: {exc}'))
    return dict(status='FAIL' if matches else ('INCOMPLETE' if errors else 'PASS'),
                started_utc=started, finished_utc=utc_now(), excluded_auditor_pid=own_pid,
                auditor_uid=own_uid, scanned_processes=scanned, matches=matches,
                errors=errors, vanished_during_read=vanished,
                inaccessible_other_uid=inaccessible_other_uid,
                scope='Exact isolated nixie executable/argv0, mapped isolated sidecar, or exact --root argument from supplied case launch records. No substring/command-string matching; other-user inaccessible maps are outside the complete visibility claim. Point-in-time sequential /proc snapshot, not continuous monitoring.')


def git_bytes(repo, args):
    env = dict(os.environ, GIT_OPTIONAL_LOCKS='0', GIT_PAGER='cat')
    started = time.monotonic_ns()
    result = subprocess.run(['git', *args], cwd=repo, env=env,
                            stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                            timeout=30, check=False)
    if result.returncode:
        raise RuntimeError(f'git {args!r} exited {result.returncode}: {result.stderr.decode("utf-8", "replace").strip()}')
    return result.stdout, dict(argv=['git', *args], exit_code=result.returncode,
                              elapsed_ns=time.monotonic_ns() - started,
                              stderr=result.stderr.decode('utf-8', 'replace'))


def case_scope(batch_paths, experiment_parent):
    roots, records, errors = set(), [], []
    for path in batch_paths:
        batch = path.resolve()
        manifest_path = batch / 'design.json' if batch.is_dir() else batch
        manifest = load(manifest_path)
        batch = manifest_path.parent
        for case in manifest['cases']:
            mirror = (batch / case['root']).resolve()
            launches = mirror / 'launch-commands.jsonl'
            if not launches.exists():
                records.append(dict(case_id=case['case_id'], mirror=str(mirror), status='NO_LAUNCH_RECORD'))
                continue
            case_roots = set()
            for line in launches.read_text(encoding='utf-8-sig').splitlines():
                if not line.strip():
                    continue
                argv = json.loads(line)['argv']
                indices = [index for index, value in enumerate(argv[:-1]) if value == '--root']
                if len(indices) != 1:
                    errors.append(f'{launches}: expected exactly one --root argument')
                    continue
                value = argv[indices[0] + 1]
                candidate = Path(value)
                # E3/E4 Windows mirrors and Linux execution dirs share a basename.
                if (not candidate.is_absolute() or candidate.parent != experiment_parent
                        or candidate.name != mirror.name or not candidate.name.startswith('resume-')):
                    errors.append(f'{launches}: unexpected recorded Linux case root {value!r}')
                    continue
                case_roots.add(value)
            if len(case_roots) != 1:
                errors.append(f'{launches}: inconsistent worker case roots')
            roots.update(case_roots)
            records.append(dict(case_id=case['case_id'], mirror=str(mirror),
                                roots=sorted(case_roots), launch_records_sha256=sha(launches)))
    return roots, records, errors


def run(args):
    if not sys.platform.startswith('linux'):
        raise SystemExit('Execution is Linux-only; this script does not start WSL. Windows AST/static checks are safe.')
    if args.output.exists():
        raise SystemExit('Refusing to overwrite an existing report')
    manifest_path = args.build_manifest.resolve()
    manifest = load(manifest_path)
    isolated = Path(manifest['source_root'])
    original = args.original_repo.resolve()
    errors = []
    if manifest.get('status') != 'PASS' or not isolated.is_absolute() or isolated == original:
        raise SystemExit('Invalid build manifest or isolated/original root distinction')
    result = dict(schema='final-source-cleanup-audit-v1', started_utc=utc_now(),
                  build_manifest=str(manifest_path), build_manifest_sha256=sha(manifest_path),
                  auditor_sha256=sha(Path(__file__)), isolated_source_root=str(isolated),
                  original_source_root=str(original), errors=errors)
    comparisons = []

    def compare_file(path, expected_sha, kind, expected_bytes=None):
        row = dict(path=str(path), kind=kind, expected_sha256=expected_sha)
        try:
            row['actual_sha256'] = sha(path)
            row['actual_bytes'] = path.stat().st_size
            if expected_bytes is not None:
                row['expected_bytes'] = expected_bytes
            row['status'] = 'PASS' if row['actual_sha256'] == expected_sha and (expected_bytes is None or row['actual_bytes'] == expected_bytes) else 'FAIL'
        except OSError as exc:
            row.update(status='FAIL', error=f'{type(exc).__name__}: {exc}')
        if row['status'] != 'PASS':
            errors.append(f'{kind} mismatch/unreadable: {path}')
        comparisons.append(row)

    for relative, expected in manifest['source_files'].items():
        path = isolated / relative
        if Path(relative).is_absolute() or not under(path.resolve(), isolated.resolve()):
            errors.append(f'Invalid isolated source path: {relative}')
            continue
        compare_file(path, expected['sha256'], 'isolated_manifest_source', expected['bytes'])
    for filename, expected in manifest['binary_sha256'].items():
        if Path(filename).name != filename:
            errors.append(f'Invalid isolated binary basename: {filename}')
            continue
        compare_file(isolated / 'target' / 'release' / filename, expected, 'isolated_binary')
    for filename, expected in manifest['original_binary_sha256'].items():
        if Path(filename).name != filename:
            errors.append(f'Invalid original binary basename: {filename}')
            continue
        compare_file(original / 'target' / 'release' / filename, expected, 'original_binary')
    result['file_comparisons'] = comparisons
    try:
        diff, observation = git_bytes(original, ['diff', '--binary'])
        actual = hashlib.sha256(diff).hexdigest()
        result['original_unstaged_diff'] = dict(**observation, actual_sha256=actual,
            expected_sha256=manifest['original_diff_sha256'], bytes=len(diff),
            status='PASS' if actual == manifest['original_diff_sha256'] else 'FAIL')
        if actual != manifest['original_diff_sha256']:
            errors.append('Original git diff --binary bytes differ from build baseline')
        # Informational current state only: the build did not freeze these.
        head, head_observation = git_bytes(original, ['rev-parse', 'HEAD'])
        untracked, untracked_observation = git_bytes(original, ['ls-files', '--others', '--exclude-standard', '-z'])
        staged, staged_observation = git_bytes(original, ['diff', '--cached', '--binary'])
        result['original_current_only'] = dict(head=head.decode('ascii').strip(),
            head_command=head_observation,
            untracked_paths=[part.decode('utf-8', 'surrogateescape') for part in untracked.split(b'\0') if part],
            untracked_command=untracked_observation, staged_diff_sha256=hashlib.sha256(staged).hexdigest(),
            staged_diff_bytes=len(staged), staged_command=staged_observation,
            comparison_status='NO_BUILD_BASELINE',
            scope='No unchanged assertion for HEAD/index identity, untracked/ignored files, or full original tree bytes. git diff --binary compares tracked unstaged delta against the current index only.')
    except (OSError, RuntimeError, subprocess.TimeoutExpired) as exc:
        errors.append(f'Original git check failed: {type(exc).__name__}: {exc}')
    try:
        roots, cases, scope_errors = case_scope(args.case_batch, isolated.parent)
        errors.extend(scope_errors)
        result['case_scope'] = dict(known_linux_roots=sorted(roots), cases=cases,
                                  supplied_batches=[str(path.resolve()) for path in args.case_batch])
        result['process_snapshot'] = process_snapshot(str(isolated / 'target/release/nixie'),
            str(isolated / 'target/release/libnixiesidecar.so'), roots)
        if result['process_snapshot']['status'] != 'PASS':
            errors.append('Scoped process snapshot has residual processes or incomplete same-user visibility')
    except (OSError, ValueError, KeyError, TypeError) as exc:
        errors.append(f'Process scope/snapshot failed: {type(exc).__name__}: {exc}')
    result.update(status='FAIL' if errors else 'PASS', finished_utc=utc_now(),
        scope='Only manifest-listed isolated source files and two build-declared binaries, original build-declared binaries, original tracked unstaged diff bytes, and a current exact-path process snapshot are checked. No GPU API was used and no process was stopped.',
        limitations=['Build source_files is a bounded list, not a whole isolated tree manifest.',
                     'No build baseline exists here for original untracked/ignored file bytes, Git HEAD/index identity, or every source byte; those are not claimed unchanged.',
                     'Process observations are sequential and point-in-time; other-user inaccessible mappings and later process starts are not excluded.',
                     'This script does not assert CUDA memory, SHM namespace or client registry cleanup; per-case recorded cleanup is independently audited elsewhere.'])
    with args.output.open('x', encoding='utf-8') as stream:
        json.dump(result, stream, indent=2, ensure_ascii=True)
        stream.write('\n')
    print(json.dumps(dict(status=result['status'], output=str(args.output), errors=errors,
                         compared_files=len(comparisons), residual_processes=len(result.get('process_snapshot', {}).get('matches', []))), indent=2))
    return 0 if result['status'] == 'PASS' else 1


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--build-manifest', required=True, type=Path)
    parser.add_argument('--original-repo', type=Path, default=Path('/home/biubiu/Nixie'))
    parser.add_argument('--case-batch', required=True, type=Path, action='append',
                        help='E3/E4 batch directory or design.json; repeat for all relevant batches.')
    parser.add_argument('--output', required=True, type=Path, help='New report path; never overwritten.')
    raise SystemExit(run(parser.parse_args()))

#!/usr/bin/env python3
"""Lightweight cross-platform reproduction runner for the Lotus evaluation package.

Standard library only. Wraps the existing sealed checks and writes a receipt to a
fresh directory outside the package. It never installs anything, never writes into
the package tree, and never ports the Windows-only native centre worker.
"""
import argparse
import datetime
import importlib.metadata
import json
import os
import platform
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent
LEVELS = ('integrity', 'cpu', 'cuda', 'windows-native')
STEP_TIMEOUT = 300


def inside_root(path):
    path = path.resolve()
    return path == ROOT or ROOT in path.parents


def dist_version(name):
    try:
        return importlib.metadata.version(name)
    except importlib.metadata.PackageNotFoundError:
        return None


def git_commit():
    if not (ROOT / '.git').exists() or shutil.which('git') is None:
        return None
    try:
        r = subprocess.run(['git', '-C', str(ROOT), 'rev-parse', 'HEAD'], capture_output=True, text=True, timeout=20)
        return r.stdout.strip() or None
    except Exception:
        return None


def probe(code):
    """Run a short probe in a child interpreter; return (ok, last stdout line or stderr tail)."""
    try:
        r = subprocess.run([sys.executable, '-B', '-c', code], capture_output=True, text=True, timeout=120, cwd=str(ROOT))
    except Exception as error:
        return False, type(error).__name__ + ': ' + str(error)
    if r.returncode == 0:
        return True, r.stdout.strip().splitlines()[-1] if r.stdout.strip() else ''
    return False, (r.stderr.strip().splitlines() or [''])[-1]


def highlight(text, limit=6, width=240):
    lines = [line.rstrip()[:width] for line in text.splitlines() if line.strip()]
    return lines[-limit:]


def json_summary(text):
    try:
        data = json.loads(text)
        return data if isinstance(data, dict) else None
    except Exception:
        return None


class Runner:
    def __init__(self, out):
        self.out = out
        self.steps = []
        self.env = dict(os.environ, PYTHONDONTWRITEBYTECODE='1', PYTHONIOENCODING='utf-8')

    def record(self, name, status, command=None, exit_code=None, duration=0.0, stdout='', stderr='', reason=None, details=None):
        entry = dict(step=name, status=status, command=command, exit_code=exit_code,
                     duration_s=round(duration, 3), reason=reason,
                     stdout_highlights=highlight(stdout), stderr_highlights=highlight(stderr))
        if details is not None:
            entry['details'] = details
        self.steps.append(entry)
        print(f'[{status}] {name}' + (f' ({reason})' if reason else '') + f'  exit={exit_code}  {duration:.3f}s', flush=True)
        return entry

    def run(self, name, args, cwd=None, timeout=STEP_TIMEOUT, log=None):
        command = [str(a) for a in args]
        start = time.perf_counter()
        try:
            r = subprocess.run(command, cwd=str(cwd or ROOT), env=self.env,
                               capture_output=True, text=True, encoding='utf-8', errors='replace', timeout=timeout)
            code, out, err = r.returncode, r.stdout, r.stderr
        except subprocess.TimeoutExpired as error:
            code = None
            out = error.stdout.decode('utf-8', 'replace') if isinstance(error.stdout, bytes) else (error.stdout or '')
            err = 'Timed out after %ss' % timeout
        except OSError as error:
            code, out, err = None, '', type(error).__name__ + ': ' + str(error)
        duration = time.perf_counter() - start
        shown = ['python' if c == sys.executable else (os.path.relpath(c, ROOT) if c.startswith(str(ROOT) + os.sep) else c) for c in command]
        entry = self.record(name, 'PASSED' if code == 0 else 'FAILED', shown, code, duration, out, err)
        if code != 0 and log is not None and Path(log).is_file():
            entry['stderr_highlights'] += ['worker.log: ' + s for s in highlight(Path(log).read_text(encoding='utf-8', errors='replace'))]
        return entry, out

    def skip(self, name, reason):
        return self.record(name, 'SKIPPED', reason=reason)


def choose_out(value):
    if value is not None:
        out = Path(value).expanduser()
        return out if out.is_absolute() else Path.cwd() / out
    stamp = datetime.datetime.now().strftime('%Y%m%d-%H%M%S')
    bases = []
    if not inside_root(Path.cwd()):
        bases.append(Path.cwd())
    bases.append(Path(tempfile.gettempdir()))
    for base in bases:
        candidate = base / ('lotus-reproduce-' + stamp)
        if not inside_root(candidate) and not candidate.exists():
            return candidate
    return Path(tempfile.gettempdir()) / ('lotus-reproduce-' + stamp + '-' + os.urandom(3).hex())


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('--level', choices=LEVELS, default='cpu')
    parser.add_argument('--out', type=Path, help='Fresh output directory outside the package (default: timestamped directory in the current folder if outside the package, else the temp folder)')
    args = parser.parse_args()
    level = args.level
    out = choose_out(args.out)
    if inside_root(out):
        parser.error('--out must be outside the sealed package: ' + str(out))
    if out.exists():
        parser.error('--out must be a fresh directory (already exists): ' + str(out))
    out.mkdir(parents=True)
    started = datetime.datetime.now().astimezone()
    clock = time.perf_counter()
    runner = Runner(out)
    py = sys.executable

    manifest = json.loads((ROOT / 'MANIFEST.json').read_text(encoding='utf-8'))
    numpy_ok, numpy_info = probe('import numpy; print(numpy.__version__)')
    tpc_ok, tpc_info = probe('import threadpoolctl; print(threadpoolctl.__version__)')
    cuda_ok, cuda_info = probe('import cupy; cupy.cuda.Device().synchronize(); print(cupy.__version__)')
    environment = dict(
        python=sys.version.split()[0], python_executable=py,
        os=platform.platform(), system=platform.system(), machine=platform.machine(),
        numpy=dist_version('numpy'), threadpoolctl=dist_version('threadpoolctl'),
        cupy_cuda13x=dist_version('cupy-cuda13x'), cupy_cuda12x=dist_version('cupy-cuda12x'),
        numpy_importable=numpy_ok, threadpoolctl_importable=tpc_ok, cuda_usable=cuda_ok,
        cuda_probe=('cupy ' + cuda_info) if cuda_ok else cuda_info,
        git_commit=git_commit(), manifest_schema=manifest.get('schema'),
        recorded_reference_environment='benchmark/requirements-reference.txt')

    # 1-3: standard-library checks, all levels
    runner.run('verify_release', [py, '-B', ROOT / 'verify_release.py'])
    runner.run('samples_check', [py, '-B', ROOT / 'samples/check_samples.py', '--out', out / 'samples'])
    runner.run('socket_receipt_check', [py, '-B', ROOT / 'socket/check_socket.py', '--receipt', ROOT / 'examples/host-socket-receipt.json'])

    # 4-5: numerical preflight and benchmark smoke, cpu/cuda/windows-native
    backend = 'cuda' if level == 'cuda' else 'cpu'
    if level != 'integrity':
        if not numpy_ok:
            runner.skip('preflight', 'numpy is not importable: ' + numpy_info)
        elif backend == 'cuda' and not cuda_ok:
            runner.skip('preflight', 'CUDA/CuPy unavailable: ' + cuda_info)
        else:
            runner.run('preflight_verify_package', [py, '-B', ROOT / 'preflight/verify_package.py'])
            runner.run('preflight_' + backend, [py, '-B', ROOT / 'preflight/preflight.py', '--backend', backend,
                                               '--dimension', '512', '--trials', '1', '--out', out / 'preflight'],
                       log=out / 'preflight' / 'worker.log')

        bench_dir = out / 'benchmark'
        if not numpy_ok:
            runner.skip('benchmark', 'numpy is not importable: ' + numpy_info)
        elif not tpc_ok:
            runner.skip('benchmark', 'threadpoolctl is not importable: ' + tpc_info)
        elif backend == 'cuda' and not cuda_ok:
            runner.skip('benchmark', 'CUDA/CuPy unavailable: ' + cuda_info)
        else:
            runner.run('benchmark_verify_package', [py, '-B', ROOT / 'benchmark/verify_package.py'])
            entry, _ = runner.run('benchmark_smoke_' + backend, [py, '-B', ROOT / 'benchmark/run_benchmark.py', '--mode', 'smoke',
                                                               '--backend', backend, '--out', bench_dir],
                                  log=bench_dir / 'worker.log')
            if entry['status'] == 'PASSED':
                metrics = json.loads((bench_dir / 'metrics.json').read_text(encoding='utf-8'))
                entry['details'] = {k: metrics.get(k) for k in ('status', 'mode', 'checks', 'passing_checks', 'timing_sessions', 'candidate_executed')}
                replay, text = runner.run('benchmark_replay', [py, '-B', ROOT / 'benchmark/replay_results.py', bench_dir])
                summary = json_summary(text)
                if summary:
                    replay['details'] = {k: summary.get(k) for k in ('status', 'timed_outputs', 'complete_vectors')}
                if replay['status'] == 'PASSED':
                    summ, text = runner.run('benchmark_summarize', [py, '-B', ROOT / 'benchmark/summarize_results.py', bench_dir,
                                                                   '--out', out / 'benchmark-summary.json'])
                    summary = json_summary(text)
                    if summary:
                        summ['details'] = {k: summary.get(k) for k in ('status', 'cases', 'timing_sessions')}
                else:
                    runner.skip('benchmark_summarize', 'independent replay did not pass')
            else:
                runner.skip('benchmark_replay', 'benchmark run did not pass')
                runner.skip('benchmark_summarize', 'benchmark run did not pass')

    # 6: Windows-native central tests
    if level == 'windows-native':
        exe = ROOT / 'app/bin/lotus-center.exe'
        if platform.system() != 'Windows' or platform.machine().lower() not in ('amd64', 'x86_64'):
            runner.skip('windows_native_center', 'app/bin/lotus-center.exe is Windows x64 only and is not ported; host is '
                        + platform.system() + ' ' + platform.machine())
        elif not exe.is_file():
            runner.record('windows_native_center', 'FAILED', reason='app/bin/lotus-center.exe missing')
        else:
            center = out / 'center'
            center.mkdir()
            for key in ('probability', 'wave', 'word64'):
                receipt = center / (key + '-RECEIPT.json')
                start = time.perf_counter()
                try:
                    r = subprocess.run([str(exe)], input=json.dumps({'key': key}), capture_output=True, text=True,
                                       encoding='utf-8', timeout=120, cwd=str(center), env=runner.env)
                    code, serr = r.returncode, r.stderr
                    if code == 0:
                        receipt.write_text(r.stdout, encoding='utf-8')
                except Exception as error:
                    code, serr = None, type(error).__name__ + ': ' + str(error)
                runner.record('center_run_' + key, 'PASSED' if code == 0 else 'FAILED', ['app/bin/lotus-center.exe'],
                              code, time.perf_counter() - start, '', serr, details={'stdin': json.dumps({'key': key})})
                if code != 0:
                    continue
                entry, text = runner.run('center_check_' + key, [py, '-B', ROOT / 'app/runtime/check_center.py', receipt], cwd=center)
                summary = json_summary(text)
                if summary:
                    entry['details'] = {k: summary.get(k) for k in ('status', 'key', 'cases', 'fullRecoveryMatched')}
                    if summary.get('status') != 'passed' or summary.get('key') != key:
                        entry['status'] = 'FAILED'
    else:
        runner.skip('windows_native_center', 'only run with --level windows-native on Windows x64; app/bin/lotus-center.exe is Windows x64 only and is not ported')

    counts = {k: sum(1 for s in runner.steps if s['status'] == k) for k in ('PASSED', 'FAILED', 'SKIPPED')}
    overall = 'FAILED' if counts['FAILED'] else 'PASSED'
    receipt = dict(schema='lotus.reproduction-receipt/1', level=level, overall=overall, counts=counts,
                   started=started.isoformat(timespec='seconds'), total_duration_s=round(time.perf_counter() - clock, 3),
                   output_directory=str(out), environment=environment, steps=runner.steps,
                   scope='Wraps the existing sealed package checks. Integrity hashes do not authenticate authorship. '
                         'Smoke/preflight timings are functional checks, not sustained performance or energy claims. '
                         'Windows-native centre tests require Windows x64; the Electron desktop app is not exercised here.')
    (out / 'reproduction-receipt.json').write_text(json.dumps(receipt, indent=2) + '\n', encoding='utf-8')

    md = ['# Lotus evaluation reproduction receipt', '',
          f'- Level: `{level}`', f'- Overall: **{overall}**',
          f"- Steps: {counts['PASSED']} passed, {counts['FAILED']} failed, {counts['SKIPPED']} skipped",
          f"- Started: {receipt['started']} (runner local time), total {receipt['total_duration_s']} s",
          f"- Git commit: `{environment['git_commit'] or 'unavailable (not a git checkout)'}`",
          f"- Manifest schema: `{environment['manifest_schema']}`", '',
          '## Environment', '',
          f"- Python {environment['python']} ({py})",
          f"- OS: {environment['os']} / {environment['machine']}",
          f"- numpy: {environment['numpy'] or 'not installed'}; threadpoolctl: {environment['threadpoolctl'] or 'not installed'}; "
          f"cupy-cuda13x: {environment['cupy_cuda13x'] or 'not installed'}; CUDA usable: {environment['cuda_usable']}", '',
          '## Steps', '', '| # | Step | Status | Exit | Seconds | Note |', '|---|---|---|---|---|---|']
    for i, s in enumerate(runner.steps, 1):
        note = s['reason'] or ''
        if s.get('details'):
            note = (note + ' ' + json.dumps(s['details'])).strip()
        if s['status'] == 'FAILED' and s['stderr_highlights']:
            note = (note + ' ' + s['stderr_highlights'][-1]).strip()
        md.append(f"| {i} | {s['step']} | {s['status']} | {'' if s['exit_code'] is None else s['exit_code']} | {s['duration_s']} | {note.replace('|', '/')} |")
    md += ['', '## Scope', '', receipt['scope'], '']
    (out / 'reproduction-receipt.md').write_text('\n'.join(md), encoding='utf-8')
    print(f'Overall {overall}: {counts}  receipts: {out / "reproduction-receipt.json"} , {out / "reproduction-receipt.md"}')
    return 1 if counts['FAILED'] else 0


if __name__ == '__main__':
    sys.exit(main())

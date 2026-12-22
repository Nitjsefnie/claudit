#!/usr/bin/env python3
"""Count the C lines the shell-command analysis executes per parse pass.

Compiled code retires no bytecodes, so ``reparse_bench.py`` cannot see
``native/src/sh_*.c``. This builds a scratch copy of ``native/`` with
``CLAUDIT_NATIVE_COVERAGE=1``, parses the pinned workload through
``parse_file`` in one child ``PASSES`` times and in another zero times,
and differences their ``gcov`` line counts: unmoved by machine load and
unprivileged (``perf stat`` finds no events on a hosted runner). gcov's
counts follow the gcc that built the code, so CI runs ``--write`` in the
image ``.github/actions/reparse-bench/Dockerfile`` pins. Address
randomisation moves the address-keyed hash table's probes by about a
hundred lines per pass, far inside a 0.1 step of the unit (30,000
lines, so the 1.5 gap is about 5%). Any failure, or an unreached
``sh_*.c`` file, writes no total, and ``--check`` fails on that.

  python3 scripts/ci/reparse_native.py --write m.json    # build, measure
  python3 scripts/ci/reparse_native.py --check m.json    # gate it
  python3 scripts/ci/reparse_native.py --tighten m.json  # seed or tighten
"""
from __future__ import annotations

import argparse
import importlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
from decimal import Decimal
from pathlib import Path

if __package__:
    # pylint: disable-next=relative-beyond-top-level,no-name-in-module
    from . import thresholds
else:
    thresholds = importlib.import_module('thresholds')

ROOT = Path(__file__).resolve().parents[2]
NATIVE = ROOT / 'native'
WORKLOAD = Path(__file__).resolve().with_name('reparse_native_files.txt')
FAMILY = thresholds.REPARSE_NATIVE_FAMILY
UNIT = thresholds.REPARSE_NATIVE_UNIT
LINES_PER_UNIT = 30_000
PASSES = 3
GAP = thresholds.CALIBRATION_GAP
TIMEOUT_S = 300
_QUANTUM = Decimal('0.1')


def workload(path: Path = WORKLOAD) -> list[str]:
    paths = []
    for line in path.read_text(encoding='utf-8').splitlines():
        line = line.strip()
        if line and not line.startswith('#'):
            if not (ROOT / line).is_file():
                raise ValueError(f'{path}: {line} is not a file')
            paths.append(line)
    if not paths:
        raise ValueError(f'{path}: the workload is empty')
    return paths


def _run(command, **kwargs) -> None:
    done = subprocess.run(command, capture_output=True, text=True,
                          timeout=TIMEOUT_S, check=False, **kwargs)
    if done.returncode != 0:
        raise ValueError(f'{Path(command[0]).name} exited {done.returncode}:'
                         f' {(done.stderr or done.stdout).strip()[-300:]}')


def build(native: Path, scratch: Path) -> tuple[Path, Path]:
    source = scratch / 'native'
    shutil.copytree(native, source,
                    ignore=shutil.ignore_patterns('build', '*.egg-info'))
    lib = scratch / 'lib'
    _run([sys.executable, '-m', 'pip', 'install', '--quiet',
          '--no-build-isolation', '--no-deps', '--no-cache-dir',
          '--target', str(lib), str(source)],
         env=dict(os.environ, CLAUDIT_NATIVE_COVERAGE='1'))
    notes = sorted(source.glob('build/*/src/sh_module.gcno'))
    if len(notes) != 1:
        raise ValueError(f'expected one coverage object directory, found '
                         f'{len(notes)}')
    return lib, notes[0].parent


def _child(lib: Path, passes: int, paths: list[str]) -> int:
    sys.path[:0] = [str(lib), str(ROOT)]
    # pylint: disable-next=import-outside-toplevel
    from backend import parse
    loaded = Path(sys.modules['claudit_shell'].__file__ or '').resolve()
    if lib.resolve() not in loaded.parents:
        raise ValueError(f'claudit_shell loaded from {loaded}, not {lib}')
    blobs = [(path, (ROOT / path).read_bytes()) for path in paths]
    for _ in range(passes):
        for path, blob in blobs:
            parse.parse_file(path, blob)
    return 0


def executed_lines(objects: Path) -> dict[str, int]:
    gcov = shutil.which('gcov')
    if gcov is None:
        raise ValueError('gcov is not installed')
    totals: dict[str, int] = {}
    for gcda in sorted(objects.glob('sh_*.gcda')):
        done = subprocess.run(
            [gcov, '--json-format', '--stdout', '--object-directory',
             str(objects), str(gcda)], capture_output=True, text=True,
            timeout=TIMEOUT_S, check=True, cwd=objects)
        for document in done.stdout.splitlines():
            for record in json.loads(document)['files']:
                name = Path(record['file']).name
                if name.startswith('sh'):
                    totals[name] = totals.get(name, 0) + sum(
                        line['count'] for line in record['lines'])
    return totals


def _counted_child(lib: Path, objects: Path, passes: int,
                   paths: list[str]) -> dict[str, int]:
    for gcda in objects.glob('*.gcda'):
        gcda.unlink()
    _run([sys.executable, str(Path(__file__).resolve()), '--child',
          str(lib), str(passes), *paths],
         env=dict(os.environ, PYTHONHASHSEED='0', PYTHONDONTWRITEBYTECODE='1'))
    return executed_lines(objects)


def measure(native: Path = NATIVE, passes: int = PASSES) -> dict:
    paths = workload()
    with tempfile.TemporaryDirectory() as scratch:
        lib, objects = build(native, Path(scratch))
        idle = _counted_child(lib, objects, 0, paths)
        busy = _counted_child(lib, objects, passes, paths)
    per_pass = {name: (count - idle.get(name, 0)) // passes
                for name, count in sorted(busy.items())}
    unreached = sorted(source.name for source in native.glob('src/sh_*.c')
                       if per_pass.get(source.name, 0) <= 0)
    if unreached:
        raise ValueError('the workload reaches no line of '
                         + ', '.join(unreached))
    total = Decimal(sum(per_pass.values())) / LINES_PER_UNIT
    return {'unit': UNIT, 'passes': passes, 'files': len(paths),
            'lines_per_pass': per_pass, 'note': '',
            'total': str(total.quantize(_QUANTUM))}


def report(measurement: dict) -> str:
    if measurement.get('total') is None:
        return f'native reparse work: NOT MEASURED ({measurement.get("note")})'
    lines = [f'native reparse work {measurement["total"]} {UNIT} over '
             f'{measurement["files"]} fixtures x {measurement["passes"]} '
             'passes; executed C lines per pass:', '']
    lines += [f'    {name:<16} {count:>10}'
              for name, count in measurement['lines_per_pass'].items()]
    return '\n'.join(lines)


def check(path: Path, thresholds_path: Path) -> int:
    measurement = json.loads(path.read_text(encoding='utf-8'))
    record = thresholds.load(thresholds_path).get(FAMILY)
    if measurement.get('total') is None:
        print(report(measurement), file=sys.stderr)
        return 1
    total = Decimal(measurement['total'])
    if record is None:
        print(f'no {FAMILY} budget recorded ({total} {UNIT} measured)')
        return 0
    if total > record['floor']:
        print(f'native reparse work over its recorded budget: {total} '
              f'{UNIT}, floor {record["floor"]}. '
              + thresholds.REPARSE_NATIVE_REMEDY, file=sys.stderr)
        return 1
    print(f'native reparse work within budget: {total} {UNIT}, '
          f'floor {record["floor"]}')
    return 0


def tighten(path: Path, thresholds_path: Path) -> int:
    total = json.loads(path.read_text(encoding='utf-8')).get('total')
    if total is None:
        raise ValueError(f'{path}: not measured, nothing to record')
    measured = thresholds.count_value(Decimal(total), f'{path}: total')
    data = thresholds.load(thresholds_path)
    recorded = data.get(FAMILY)
    if recorded is not None and recorded['measured'] - measured <= GAP:
        print(f'{FAMILY} did not beat {recorded["measured"]} by more than '
              f'{GAP}: nothing to tighten')
        return 0
    data[FAMILY] = {'measured': measured, 'floor': measured + GAP}
    thresholds.write(thresholds_path, data)
    print(f'{"tightened" if recorded else "seeded"} {FAMILY}: floor '
          f'{measured + GAP} {UNIT} (measured {measured})')
    return 0


def _parser():
    parser = argparse.ArgumentParser(description=__doc__)
    modes = parser.add_mutually_exclusive_group(required=True)
    modes.add_argument('--write', type=Path, metavar='MEASUREMENT',
                       help='build, measure, write and print the reading')
    modes.add_argument('--check', type=Path, metavar='MEASUREMENT',
                       help='gate a written measurement')
    modes.add_argument('--tighten', type=Path, metavar='MEASUREMENT',
                       help='seed or tighten the recorded budget')
    modes.add_argument('--child', nargs='+', help=argparse.SUPPRESS)
    parser.add_argument('--native', type=Path, default=NATIVE,
                        help='the extension sources to build and measure')
    parser.add_argument('--thresholds', type=Path,
                        default=thresholds.THRESHOLDS, help=argparse.SUPPRESS)
    return parser


def main(argv=None):
    args = _parser().parse_args(argv)
    try:
        if args.child:
            return _child(Path(args.child[0]), int(args.child[1]),
                          args.child[2:])
        if args.check is not None:
            return check(args.check, args.thresholds)
        if args.tighten is not None:
            return tighten(args.tighten, args.thresholds)
        try:
            measurement = measure(args.native.resolve())
        except (OSError, ValueError, KeyError,
                subprocess.SubprocessError) as error:
            measurement = {'unit': UNIT, 'total': None, 'note': str(error)}
        args.write.write_text(json.dumps(measurement, indent=2) + '\n',
                              encoding='utf-8')
        print(report(measurement))
        return 0 if measurement['total'] is not None else 1
    except (OSError, ValueError) as error:
        print(str(error), file=sys.stderr)
        return 1


if __name__ == '__main__':
    raise SystemExit(main())

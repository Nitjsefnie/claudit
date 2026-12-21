#!/bin/sh
# ASan+UBSan libFuzzer run of both extensions, each for half of SECONDS and
# seeded from fixtures/; from the repo root:
# native/fuzz/run.sh [SECONDS] [WORKDIR] (env CLAUDIT_PYTHON, clang).
set -eu
seconds=$((${1:-60} / 2))
work=${2:-$(mktemp -d)}
python=${CLAUDIT_PYTHON:-python3}
here=$(dirname "$0")

inc=$("$python" -c 'import sysconfig; print(sysconfig.get_paths()["include"])')
libdir=$("$python" -c 'import os, sys, sysconfig; d = sysconfig.get_config_var("LIBDIR"); print(d if os.path.isdir(d) else os.path.join(sys.base_prefix, "lib"))')
ver=$("$python" -c 'import sysconfig; print(sysconfig.get_config_var("LDVERSION"))')

mkdir -p "$work/claudit_json.corpus" "$work/claudit_shell.corpus"
find fixtures -name '*.jsonl' -type f | while read -r f; do
  split -l 1 -a 5 "$f" "$work/claudit_json.corpus/$(echo "$f" | tr '/' '_')."
done
"$python" - "$work/claudit_shell.corpus" <<'PY'
import json, pathlib, sys

def commands(value):
    if isinstance(value, str) and value.startswith("{"):
        try:
            value = json.loads(value)
        except ValueError:
            return
    if isinstance(value, dict):
        yield from (v for k, v in value.items() if k in ("command", "cmd", "input") and isinstance(v, str))
        value = list(value.values())
    for item in value if isinstance(value, list) else ():
        yield from commands(item)

for path in pathlib.Path("fixtures").rglob("*.jsonl"):
    for number, line in enumerate(path.read_text(encoding="utf-8", errors="replace").splitlines()):
        for index, command in enumerate(commands(line)):
            seed = pathlib.Path(sys.argv[1], f"{path.stem}.{number}.{index}")
            seed.write_bytes(b"\0" + command.encode("utf-8", "replace"))
PY

for name in claudit_json claudit_shell; do
  clang -g -O1 -fno-omit-frame-pointer \
    -fsanitize=fuzzer,address,undefined -fno-sanitize-recover=undefined \
    -I"$inc" "$here"/../src/*.c \
    "$here/fuzz_$name.c" \
    -L"$libdir" -lpython"$ver" -Wl,-rpath,"$libdir" -o "$work/fuzz_$name"
  PYTHONMALLOC=malloc "$work/fuzz_$name" -max_total_time="$seconds" \
    -max_len=65536 -timeout=30 -rss_limit_mb=4096 \
    -artifact_prefix="$work/" "$work/$name.corpus"
done

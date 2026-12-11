#!/bin/sh
# ASan+UBSan libFuzzer run of claudit_json seeded from fixtures/; from the
# repo root: native/fuzz/run.sh [SECONDS] [WORKDIR] (env CLAUDIT_PYTHON, clang).
set -eu
seconds=${1:-60}
work=${2:-$(mktemp -d)}
python=${CLAUDIT_PYTHON:-python3}
here=$(dirname "$0")

inc=$("$python" -c 'import sysconfig; print(sysconfig.get_paths()["include"])')
libdir=$("$python" -c 'import os, sys, sysconfig; d = sysconfig.get_config_var("LIBDIR"); print(d if os.path.isdir(d) else os.path.join(sys.base_prefix, "lib"))')
ver=$("$python" -c 'import sysconfig; print(sysconfig.get_config_var("LDVERSION"))')

mkdir -p "$work/corpus"
clang -g -O1 -fno-omit-frame-pointer \
  -fsanitize=fuzzer,address,undefined -fno-sanitize-recover=undefined \
  -I"$inc" "$here"/../src/*.c \
  "$here"/fuzz_claudit_json.c \
  -L"$libdir" -lpython"$ver" -Wl,-rpath,"$libdir" -o "$work/fuzz_claudit_json"

find fixtures -name '*.jsonl' -type f | while read -r f; do
  split -l 1 -a 5 "$f" "$work/corpus/$(echo "$f" | tr '/' '_')."
done

PYTHONMALLOC=malloc "$work/fuzz_claudit_json" -max_total_time="$seconds" \
  -max_len=65536 -timeout=30 -rss_limit_mb=4096 \
  -artifact_prefix="$work/" "$work/corpus"

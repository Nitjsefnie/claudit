#!/bin/sh
# Build the claudit_json fuzz target under AddressSanitizer and
# UndefinedBehaviorSanitizer, seed it with every line of the fixtures, and
# fuzz for SECONDS (default 60). Run from the repository root:
#
#   native/fuzz/run.sh [SECONDS] [WORKDIR]
#
# WORKDIR (default a new temporary directory) receives the binary, the
# corpus and any crash file. PYTHON (default python3) is the interpreter
# whose headers and libpython the target embeds; clang must be on PATH.
# PYTHONMALLOC=malloc routes Python's allocations through malloc, so the
# sanitizer sees every object the module builds.
set -eu
seconds=${1:-60}
work=${2:-$(mktemp -d)}
python=${PYTHON:-python3}
here=$(dirname "$0")

inc=$("$python" -c 'import sysconfig; print(sysconfig.get_paths()["include"])')
# LIBDIR names the build machine's path in a relocated interpreter; then
# libpython sits under the installed prefix.
libdir=$("$python" -c 'import os, sys, sysconfig; d = sysconfig.get_config_var("LIBDIR"); print(d if os.path.isdir(d) else os.path.join(sys.base_prefix, "lib"))')
ver=$("$python" -c 'import sysconfig; print(sysconfig.get_config_var("LDVERSION"))')

mkdir -p "$work/corpus"
clang -g -O1 -fno-omit-frame-pointer \
  -fsanitize=fuzzer,address,undefined -fno-sanitize-recover=undefined \
  -I"$inc" "$here"/../src/*.c \
  "$here"/fuzz_claudit_json.c \
  -L"$libdir" -lpython"$ver" -Wl,-rpath,"$libdir" -o "$work/fuzz_claudit_json"

# One seed per fixture line.
find fixtures -name '*.jsonl' -type f | while read -r f; do
  split -l 1 -a 5 "$f" "$work/corpus/$(echo "$f" | tr '/' '_')."
done

PYTHONMALLOC=malloc "$work/fuzz_claudit_json" -max_total_time="$seconds" \
  -max_len=65536 -timeout=30 -rss_limit_mb=4096 \
  -artifact_prefix="$work/" "$work/corpus"

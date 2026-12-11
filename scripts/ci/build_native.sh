#!/usr/bin/env bash
set -eu
scripts/ci/retry.sh python -m pip install --require-hashes --only-binary=:all: -r requirements-build.txt
python -m pip install --no-build-isolation --no-cache-dir ./native

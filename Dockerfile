# Container image for the claudit service (issue #941).
#
# The image ships the code and the interpreter, nothing else: every setting
# arrives as environment at run time, the same variables the systemd unit
# hands the service through its EnvironmentFile. The command is the unit's
# ExecStart — same module, same port, same flags but the bind address (see
# the CMD below) — so the image runs the way examples/claudit.service runs
# the service.

# Patch-pinned, no digest: docker-smoke retags the cached base under this
# FROM name, and Docker refuses a tag carrying a digest. Both stages start
# from it, so the one cached base serves the whole build.
FROM mirror.gcr.io/library/python:3.15.2-slim AS build

# The compiler lives in this stage only: it builds claudit_json, the
# backend's C JSON extension (native/), into a wheel for this interpreter,
# and the final stage installs the wheel without gcc or the libc headers.
# apt's own retries and timeouts, as the workflows' apt-install composite sets them.
RUN apt-get update -o Acquire::Retries=3 -o Acquire::http::Timeout=10 -o Acquire::https::Timeout=10 \
    && apt-get install -y --no-install-recommends -o Acquire::Retries=3 -o Acquire::http::Timeout=10 \
        -o Acquire::https::Timeout=10 gcc libc6-dev \
    && rm -rf /var/lib/apt/lists/*
WORKDIR /build
COPY requirements-build.txt requirements-build.txt
COPY native/ native/
RUN pip install --no-cache-dir --require-hashes --only-binary=:all: -r requirements-build.txt \
    && pip wheel --no-cache-dir --no-build-isolation --no-deps --wheel-dir /wheels ./native

FROM mirror.gcr.io/library/python:3.15.2-slim

# Logs reach the container runtime unbuffered (the unit's journal equivalent)
# and the tree stays free of .pyc written at run time.
ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1

WORKDIR /opt/claudit

# The requirements files first, on their own, so a code-only change reuses the
# install layer.
COPY requirements-pyyaml.txt requirements-pyyaml.txt
COPY backend/requirements.txt backend/requirements.txt
RUN pip install --no-cache-dir --require-hashes --only-binary=:all: --no-binary=PyYAML -r requirements-pyyaml.txt \
    && pip install --no-cache-dir -r backend/requirements.txt

# The same unprivileged account the unit runs as, created after the pip
# layer and before any source copy: a code-only change then reuses this
# layer instead of re-running useradd and chown on every edit. The app
# writes nothing durable to disk — transcripts, aggregates and session
# state live in Postgres or in memory, and the export renderer makes its
# file with tempfile.mkstemp().
RUN useradd --system --user-group --home /opt/claudit \
        --shell /usr/sbin/nologin claudit \
    && chown -R claudit:claudit /opt/claudit

# The extension's wheel arrives through a bind mount of the build stage, so
# no copy of it stays in a layer; a native/ change rebuilds from here down.
RUN --mount=type=bind,from=build,source=/wheels,target=/wheels \
    pip install --no-cache-dir --no-index --no-deps /wheels/claudit_json-*.whl

# Exactly what the service serves and reads: the app, the browser modules,
# the static assets, the root VERSION that constants.VERSION reads, and the
# scripts/plots/ module backend/api_export.py runs as its /api/export
# subprocess (resolved relative to backend/, so the in-image path
# /opt/claudit/scripts/plots/ccusage_plot_db.py must exist). The schema
# files (db.SCHEMA_PATHS) travel with backend/; no node/npm stage is needed
# because public/vendor/ ships the pinned React, ReactDOM and Babel builds
# and their upstream licence notices. What does NOT ship:
# the render interpreter and its dependencies — the default
# CLAUDIT_EXPORT_PYTHON (/usr/bin/python3) is absent from python:slim and matplotlib
# is not in backend/requirements.txt, so in-container /api/export needs
# CLAUDIT_EXPORT_PYTHON pointed at an interpreter with the renderer's dependencies
# (e.g. a derived image); the rest of the service runs stock. --chown stamps
# the owner here rather than in a later chown layer, so the ownership of
# these files stays static with the copy itself.
COPY --chown=claudit:claudit VERSION VERSION
COPY --chown=claudit:claudit backend/ backend/
COPY --chown=claudit:claudit src/ src/
COPY --chown=claudit:claudit public/ public/
COPY --chown=claudit:claudit scripts/plots/ scripts/plots/

USER claudit

# The unit's port.
EXPOSE 8000

# python:slim ships no curl, so the probe is stdlib. urlopen raises on a
# 4xx/5xx but FOLLOWS a 3xx redirect, so the probe installs a handler that
# refuses to follow one and then asserts an explicit 2xx on the response it
# got: a redirect, a 4xx, or the 503 /health answers while the database is
# unreachable all exit non-zero and fail the check. The probe's 4 s socket
# timeout sits under HEALTHCHECK's 5 s --timeout, so a hung probe fails the
# check instead of being killed by it.
HEALTHCHECK --interval=30s --timeout=5s --start-period=60s --retries=3 \
    CMD ["python", "-c", "import urllib.request as u; H=type('H',(u.HTTPRedirectHandler,),{'redirect_request':lambda self,*a,**k:None}); r=u.build_opener(H).open('http://127.0.0.1:8000/health',timeout=4); r.read(); assert 200<=r.status<300, r.status"]

# The unit's ExecStart, verbatim apart from the bind address: a container
# listening on 127.0.0.1 is unreachable through a published port, and every
# other flag (--proxy-headers, --forwarded-allow-ips, the graceful-shutdown
# budget) is what the unit passes.
CMD ["python", "-m", "uvicorn", "backend.app:app", \
    "--host", "0.0.0.0", "--port", "8000", \
    "--proxy-headers", "--forwarded-allow-ips", "127.0.0.1", \
    "--timeout-graceful-shutdown", "5"]

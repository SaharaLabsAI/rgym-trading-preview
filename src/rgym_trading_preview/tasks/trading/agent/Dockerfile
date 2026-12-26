# The task's layer of the agent image: the Python packages an agent of this task finds installed. They are installed
# when the image is built, because the package index cannot be reached during a run (the `packages` environment
# refuses): from Debian, numpy, pandas, scipy, requests and jq; from PyPI, Hyperliquid's Python SDK (0.24.0) and
# pyarrow (17.0.0).
# - pip upgrades requests to the SDK's floor (>= 2.31). The SDK brings websocket-client, which the task's note
#   assets/common/workspace/reference/news_api.md relies on.
# - pyarrow reads the data lake's /v2 replies (Parquet and Arrow IPC: assets/common/workspace/reference/
#   bulk_data_api.md). It takes Debian's numpy.
# - constraints.txt pins every package pip installs here, the SDK's dependencies included, and both pip installs pass
#   it with -c, so a build on another day installs the same versions. It says how it was made and which of Debian's
#   packages pip leaves alone. A constraint only limits the packages it names, so the licence step checks the file
#   too (licences.py --pinned): the build stops when pip added or changed a package the file does not pin at the
#   version installed.
# - Nothing is copied from the build context: licences.py and constraints.txt are mounted from it for the one step
#   that reads them, so neither stays in a layer.
#
# Licences: Debian's packages keep theirs in /usr/share/doc/<package>/copyright. Every package pip installs here,
# the SDK's dependencies included, gets a folder under /usr/share/licenses/ with its licence texts and a SOURCE file
# that names the version: licences.py lists the installed packages before pip runs and copies the texts of each one
# pip added or changed, from its .dist-info folder.
#
# The package managers' logs, which carry the build's date, are removed in the layer that wrote them. The byte code is
# recompiled as unchecked-hash, so that a cached .pyc never depends on its source file's modification time.
#
# rgym builds this layer on whichever harness image the run uses, and on its agent base image for the `command`
# harness, and passes that image as the build argument RGYM_HARNESS_IMAGE (no default: the value is always rgym's).
# The base must be Debian with Python 3.11 and pip.
ARG RGYM_HARNESS_IMAGE
FROM ${RGYM_HARNESS_IMAGE}

RUN --mount=type=bind,source=licences.py,target=/tmp/licences.py \
    --mount=type=bind,source=constraints.txt,target=/tmp/constraints.txt \
    apt-get update \
 && apt-get install -y --no-install-recommends python3-numpy python3-pandas python3-scipy python3-requests jq \
 && python3 -B /tmp/licences.py --snapshot /tmp/before-pip.txt \
 && pip install --no-cache-dir --break-system-packages -c /tmp/constraints.txt hyperliquid-python-sdk==0.24.0 \
 && pip install --no-cache-dir --break-system-packages -c /tmp/constraints.txt pyarrow==17.0.0 \
 && python3 -c "import hyperliquid.info, numpy, pandas, scipy, requests, pyarrow.parquet, pyarrow.ipc" \
 && python3 -B /tmp/licences.py /usr/share/licenses --since /tmp/before-pip.txt --pinned /tmp/constraints.txt \
 && rm /tmp/before-pip.txt \
 && rm -rf /var/lib/apt/lists/* /var/log/dpkg.log /var/log/alternatives.log /var/log/apt/* /root/.cache \
 && find / -xdev -type d -name __pycache__ -prune -exec rm -rf {} + \
 && python3 -B -m compileall -q -f --invalidation-mode unchecked-hash \
      $(python3 -B -c "import os, sys; print(' '.join(p for p in sys.path if os.path.isdir(p)))")

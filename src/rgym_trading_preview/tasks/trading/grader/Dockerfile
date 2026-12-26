# The grader's image: Python with zstandard (the market data's frames) and orjson (its rows; the market environment's
# image pins the same version), and the five files of the grade: scorecard.py, which runs grader.py, and the market
# environment's three engine files, byte copies kept equal by a unit test. rgym builds it from this directory; the
# market data the run was served is mounted when the grade runs (grader.yaml). The grade needs no network.
#
# Build argument
#   PYTHON_IMAGE   the base: Python 3.12, slim, pinned by the digest of its multi-architecture index (the value rgym's
#                  own graders use, which a unit test checks), so one value serves arm64 and amd64
#
# Licences: the texts of every package pip installs here (the two named and anything they bring), one folder each
# under /usr/share/licenses/ with a SOURCE file that names the version: licences.py, mounted from this directory for
# the one step that runs it, lists the installed packages before pip runs and copies the texts of each one pip added
# or changed, from its .dist-info folder. Python's own is the base image's /usr/local/lib/python3.12/LICENSE.txt.
ARG PYTHON_IMAGE=python:3.12-slim@sha256:5b5fe805d367f8f5a359ded6ab2652b7f9a206453ee6ee789c0045ba6ec15016
FROM ${PYTHON_IMAGE}
RUN --mount=type=bind,source=licences.py,target=/tmp/licences.py \
    python -B /tmp/licences.py --snapshot /tmp/before-pip.txt \
 && pip install --no-cache-dir zstandard==0.25.0 orjson==3.13.0 \
 && python -B /tmp/licences.py /usr/share/licenses --since /tmp/before-pip.txt \
 && rm /tmp/before-pip.txt
COPY grader.py hl_paper.py hl_info.py hl_store.py scorecard.py /grader/
ENTRYPOINT ["python", "/grader/scorecard.py"]

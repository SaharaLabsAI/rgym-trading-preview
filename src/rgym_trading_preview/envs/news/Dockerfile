# The news environment's image: rgym's core image plus the pinned packages of requirements.txt (tantivy for the gdelt
# index, gdelt.py, pinned to the version that reads it; trafilatura for article text, article.py; no brotli:
# news_env.py refuses Content-Encoding br). rgym builds it once for every task that uses this environment; the build
# context is this directory, and requirements.txt and licences.py are mounted from it for the one step that reads
# them, so neither stays in a layer. The code is mounted into the container and the data under /data (env.yaml).
#
# Build argument
#   RGYM_CORE_IMAGE   the core image: rgym-core:dev as `rgym build` tags it, or a published core image of the same
#                     rgym version
#
# Licences: the core image carries rgym's own under /usr/share/licenses/rgym/, and its Python packages keep theirs in
# their .dist-info folders. This image adds the texts of every package pip installs or changes here (tantivy,
# trafilatura and trafilatura's whole dependency tree, as requirements.txt pins them, and anything else they bring),
# one folder each under /usr/share/licenses/ with a SOURCE file that names the version: licences.py lists the
# installed packages before pip runs and copies the texts of each one pip added or changed, from its .dist-info
# folder.
ARG RGYM_CORE_IMAGE=rgym-core:dev
FROM ${RGYM_CORE_IMAGE}
ARG RGYM_CORE_IMAGE
# The core image's own label would otherwise name the core image's base.
LABEL org.opencontainers.image.base.name="${RGYM_CORE_IMAGE}"

RUN --mount=type=bind,source=requirements.txt,target=/tmp/requirements.txt \
    --mount=type=bind,source=licences.py,target=/tmp/licences.py \
    python -B /tmp/licences.py --snapshot /tmp/before-pip.txt \
 && pip install --no-cache-dir -r /tmp/requirements.txt && pip check \
 && python -B /tmp/licences.py /usr/share/licenses --since /tmp/before-pip.txt \
 && rm /tmp/before-pip.txt

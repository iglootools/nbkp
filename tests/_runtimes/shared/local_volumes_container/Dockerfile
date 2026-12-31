# uv comes from its GitHub release, by checksum, one stage per architecture: its image is on
# ghcr.io, whose tags Renovate cannot date, so an image pin could not be both held 14 days and
# pinned by digest (containers.md › Take a tool from its GitHub release by checksum when its
# registry does not date tags, in iglootools/common). The shared preset's manager moves the
# version and both checksums together, through the GitHub release mise.toml's uv pin is read
# through too, so both copies wait out the same hold. BuildKit builds only the stage
# TARGETARCH names.
FROM scratch AS uv-amd64
ADD --checksum=sha256:0bfe1e1319fcf977189b2cae1e39de6525f9412714a580b5c6d209d03e7dceab https://github.com/astral-sh/uv/releases/download/0.13.15/uv-x86_64-unknown-linux-gnu.tar.gz /uv.tar.gz
FROM scratch AS uv-arm64
ADD --checksum=sha256:9c7ffc5ef480251577f6388ef1c09b5d717a61df5b23bdbd03ebf63ee9102767 https://github.com/astral-sh/uv/releases/download/0.13.15/uv-aarch64-unknown-linux-gnu.tar.gz /uv.tar.gz
FROM uv-${TARGETARCH} AS uv

# The base image is pinned by digest, as the other Dockerfile's is, so a repointed tag cannot
# change what the btrfs tests run on without a diff here; Renovate's dockerfile manager
# refreshes tag and digest together. Its Python patch release can differ from mise.toml's
# for a few days (see "Keep the btrfs test image's Python on the dockerfile manager" in
# docs/guidelines/testing.md). Raising the supported Python minor still moves this base image too
# (see "Python versions" in docs/building-and-testing.md).
FROM python:3.15.2-slim@sha256:65a65fc7b30b06cb6df4930fd4650697cb23f4c2698ab81fc87e4b031bc36928

# Tells what a build leaves, which has no name, from other projects': `iglootools repo project clean`.
LABEL io.github.iglootools.project=nbkp

RUN apt-get update && \
    apt-get install -y --no-install-recommends \
    btrfs-progs \
    git \
    rsync \
    xfsprogs \
    && rm -rf /var/lib/apt/lists/*

# A pinned uv binary rather than pip-installing the build tool: no PyPI resolution at image
# build time. `git` above stays needed — uv-dynamic-versioning shells out to it to resolve
# the editable install's version. Its version copies mise.toml's [tools] uv pin.
COPY --from=uv /uv.tar.gz /tmp/uv.tar.gz
RUN tar -xzf /tmp/uv.tar.gz --strip-components=1 -C /usr/local/bin \
    && rm /tmp/uv.tar.gz

# /app is a read-write bind mount of the host checkout, so everything that
# would write to it is told not to.
# See "The local volumes container" in docs/guidelines/testing.md.
ENV PYTHONDONTWRITEBYTECODE=1 \
    UV_PROJECT_ENVIRONMENT=/tmp/venv \
    UV_FROZEN=1 \
    UV_NO_SYNC=1 \
    UV_CACHE_DIR=/tmp/uv-cache \
    UV_LINK_MODE=copy \
    UV_PYTHON=/usr/local/bin/python3 \
    UV_PYTHON_DOWNLOADS=never \
    PATH=/tmp/venv/bin:$PATH

# Creates the filesystems when the container starts
COPY tests/_runtimes/shared/local_volumes_container/entrypoint.sh /entrypoint.sh
RUN chmod +x /entrypoint.sh

WORKDIR /app

ENTRYPOINT ["/entrypoint.sh"]

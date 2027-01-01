# The image of demo/compose.yaml: the storage host of `nbkp demo seed`, and nbkp for the
# laptop. Each container of the demo runs it with another command.
#
# Built with `docker buildx bake`, from the root of the repository, after the package.

# uv from its GitHub release, by checksum, as in
# tests/_runtime/shared/local_volumes_container/Dockerfile, which says why.
FROM scratch AS uv-amd64
ADD --checksum=sha256:0bfe1e1319fcf977189b2cae1e39de6525f9412714a580b5c6d209d03e7dceab https://github.com/astral-sh/uv/releases/download/0.13.15/uv-x86_64-unknown-linux-gnu.tar.gz /uv.tar.gz
FROM scratch AS uv-arm64
ADD --checksum=sha256:9c7ffc5ef480251577f6388ef1c09b5d717a61df5b23bdbd03ebf63ee9102767 https://github.com/astral-sh/uv/releases/download/0.13.15/uv-aarch64-unknown-linux-gnu.tar.gz /uv.tar.gz
FROM uv-${TARGETARCH} AS uv

# The image of nbkp/remote/testkit/dockerbuild, which docker-bake.hcl builds first.
# iglootools: ignore=image-digest it comes from this repository, not from a registry
FROM storage-host
LABEL io.github.iglootools.project=nbkp \
      org.opencontainers.image.source=https://github.com/iglootools/nbkp \
      org.opencontainers.image.description="The demo of nbkp, for demo/compose.yaml" \
      org.opencontainers.image.licenses=Apache-2.0

# uv downloads Python and the packages over HTTPS.
RUN apt-get update && \
    apt-get install -y --no-install-recommends ca-certificates \
    && rm -rf /var/lib/apt/lists/*

COPY --from=uv /uv.tar.gz /tmp/uv.tar.gz
RUN tar -xzf /tmp/uv.tar.gz --strip-components=1 -C /usr/local/bin \
    && rm /tmp/uv.tar.gz

# The Python of uv, as Debian's is too old. Each release of uv holds the checksums.
ENV UV_PYTHON_INSTALL_DIR=/opt/python \
    UV_PROJECT_ENVIRONMENT=/opt/nbkp \
    UV_LINK_MODE=copy
# The dependencies at their versions in uv.lock, then the package itself.
WORKDIR /opt/build
COPY pyproject.toml uv.lock ./
RUN uv sync --frozen --no-cache --no-default-groups --no-install-project \
    --extra docker --extra forge
COPY dist/*.whl ./
RUN uv pip install --no-cache --no-deps --python /opt/nbkp ./*.whl && \
    ln -s /opt/nbkp/bin/nbkp /usr/local/bin/nbkp
WORKDIR /

COPY demo/image/keys.sh demo/image/laptop.sh demo/image/provision.sh /demo/
COPY demo/image/nbkp-demo-provision.service /etc/systemd/system/
RUN /opt/nbkp/bin/python -c \
      'from nbkp.demo.seed import demo_polkit_rules; print(demo_polkit_rules())' \
      >/etc/polkit-1/rules.d/50-nbkp.rules && \
    systemctl enable nbkp-demo-provision.service && \
    useradd -m -s /bin/bash demo

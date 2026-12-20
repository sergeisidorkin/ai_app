# Personal OpenCode image with the same office stack as deploy/dsh/Dockerfile.
# Pin OPENCODE_VERSION and rebuild when upgrading. Do not use :latest.

FROM debian:bookworm-slim

ARG OPENCODE_VERSION=2.6.4
ARG OPENCODE_SHA256=df2551f1e95cb7f2a2582643303693faf09d0cda16689d5f9f7b1ff380bdd170
ARG OPENCODE_UID=1000
ARG OPENCODE_GID=1000

ENV OPENCODE_VERSION=${OPENCODE_VERSION} \
    HOME=/home/opencode \
    XDG_CACHE_HOME=/home/opencode/.cache \
    XDG_CONFIG_HOME=/home/opencode/.config \
    XDG_DATA_HOME=/home/opencode/.local/share \
    PATH=/usr/local/bin:${PATH}

RUN set -eux; \
    export DEBIAN_FRONTEND=noninteractive; \
    apt-get update; \
    apt-get install -y --no-install-recommends \
        bash \
        ca-certificates \
        curl \
        fonts-crosextra-caladea \
        fonts-crosextra-carlito \
        fonts-dejavu-core \
        fonts-liberation \
        git \
        libreoffice-calc \
        libreoffice-writer \
        poppler-utils \
        procps \
        python3 \
        python3-pip \
        qpdf \
        tini \
        unzip; \
    python3 -m pip install --no-cache-dir --break-system-packages \
        "openpyxl==3.1.5" \
        "pypdf==6.1.3" \
        "python-docx==1.1.2"; \
    curl -fsSL "https://opencode.ai/files/bin/${OPENCODE_VERSION}/opencode-linux-x64.tar.gz" \
        -o /tmp/opencode-linux-x64.tar.gz; \
    echo "${OPENCODE_SHA256}  /tmp/opencode-linux-x64.tar.gz" | sha256sum -c -; \
    mkdir -p /tmp/opencode-extract; \
    tar -xzf /tmp/opencode-linux-x64.tar.gz -C /tmp/opencode-extract; \
    if [ -f /tmp/opencode-extract/package/bin/opencode ]; then \
      install -m 0755 /tmp/opencode-extract/package/bin/opencode /usr/local/bin/opencode; \
    elif [ -f /tmp/opencode-extract/opencode ]; then \
      install -m 0755 /tmp/opencode-extract/opencode /usr/local/bin/opencode; \
    else \
      install -m 0755 "$(find /tmp/opencode-extract -type f -name opencode | head -n 1)" /usr/local/bin/opencode; \
    fi; \
    rm -rf /tmp/opencode-linux-x64.tar.gz /tmp/opencode-extract /tmp/opencode /tmp/package; \
    opencode --version; \
    rm -rf /var/lib/apt/lists/*

RUN set -eux; \
    groupadd --gid "${OPENCODE_GID}" opencode; \
    useradd --uid "${OPENCODE_UID}" --gid "${OPENCODE_GID}" --home-dir /home/opencode --create-home --shell /bin/bash opencode; \
    mkdir -p \
        /home/opencode/.config/opencode \
        /home/opencode/.local/share/opencode \
        /home/opencode/live-context \
        /workspace/drafts \
        /projects \
        /opt/imc/skills; \
    chown -R "${OPENCODE_UID}:${OPENCODE_GID}" /home/opencode /workspace

COPY docker-entrypoint.sh /usr/local/bin/opencode-entrypoint
COPY container-healthcheck.sh /usr/local/bin/opencode-container-healthcheck
COPY brand-proxy.py /usr/local/bin/opencode-brand-proxy
COPY branding /usr/local/share/opencode-brand
RUN chmod 0755 \
        /usr/local/bin/opencode-entrypoint \
        /usr/local/bin/opencode-container-healthcheck \
        /usr/local/bin/opencode-brand-proxy \
    && chmod -R a+rX /usr/local/share/opencode-brand

USER ${OPENCODE_UID}:${OPENCODE_GID}
WORKDIR /workspace/drafts

EXPOSE 4096

HEALTHCHECK --interval=30s --timeout=5s --start-period=40s --retries=5 \
    CMD ["opencode-container-healthcheck"]

ENTRYPOINT ["tini", "--", "opencode-entrypoint"]
CMD ["serve", "--hostname", "0.0.0.0", "--port", "4096"]

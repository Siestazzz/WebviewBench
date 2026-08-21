FROM node:22-bookworm-slim

ARG JADX_VERSION=1.5.1

RUN apt-get update \
    && apt-get install -y --no-install-recommends \
        adb \
        ca-certificates \
        curl \
        file \
        git \
        jq \
        openjdk-17-jre-headless \
        ripgrep \
        unzip \
    && rm -rf /var/lib/apt/lists/*

# JADX is installed from its upstream, cross-platform CLI release.  It needs a JRE,
# which is supplied above; no Android SDK or emulator is installed.
RUN curl --fail --location --retry 3 \
        --output /tmp/jadx.zip \
        "https://github.com/skylot/jadx/releases/download/v${JADX_VERSION}/jadx-${JADX_VERSION}.zip" \
    && unzip -q /tmp/jadx.zip -d /opt/jadx \
    && ln -s /opt/jadx/bin/jadx /usr/local/bin/jadx \
    && rm /tmp/jadx.zip

# Keep all agent CLIs in the image so benchmarks can choose the provider at run
# time. Versions are pinned by the built image digest in a real benchmark run.
RUN npm install --global @anthropic-ai/claude-code @openai/codex @qodercn-ai/qoderclicn

RUN useradd --create-home --uid 10001 --shell /bin/bash agent \
    && mkdir -p /workspace /logs /state \
    && chown -R agent:agent /workspace /logs /state

COPY --chmod=755 entrypoint.sh /usr/local/bin/agent-entrypoint
COPY --chmod=755 self-test.sh /usr/local/bin/agent-self-test

USER agent
WORKDIR /workspace
ENV HOME=/state/home \
    DISABLE_AUTOUPDATER=1 \
    PATH=/opt/jadx/bin:${PATH}

ENTRYPOINT ["/usr/local/bin/agent-entrypoint"]

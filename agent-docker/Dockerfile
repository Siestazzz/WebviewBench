ARG PYTHON_VERSION=3.11.9

FROM python:${PYTHON_VERSION}-slim-bookworm AS python-runtime

FROM node:22-bookworm-slim AS runtime-base

ARG PYTHON_VERSION
ARG JADX_VERSION=1.5.1

COPY --from=python-runtime /usr/local /usr/local

RUN test "$(python3 --version)" = "Python ${PYTHON_VERSION}"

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

# Process/network tools and a DEX disassembler for analysis when JADX cannot recover Java.
RUN apt-get update \
    && apt-get install -y --no-install-recommends \
        iproute2 \
        libsmali-java \
        net-tools \
        procps \
    && rm -rf /var/lib/apt/lists/*

RUN useradd --create-home --uid 10001 --shell /bin/bash agent \
    && mkdir -p /workspace/submission /evidence /logs /state/home \
    && chown -R agent:agent /workspace /evidence /logs /state

COPY --chmod=755 entrypoint.sh /usr/local/bin/agent-entrypoint
COPY --chmod=755 judge-entrypoint.sh /usr/local/bin/judge-entrypoint
COPY --chmod=755 self-test.sh /usr/local/bin/agent-self-test

USER agent
WORKDIR /workspace
ENV HOME=/state/home \
    DISABLE_AUTOUPDATER=1 \
    PATH=/opt/jadx/bin:${PATH}

FROM runtime-base AS test-agent
LABEL org.webviewbench.image-role="test-agent"
ENTRYPOINT ["/usr/local/bin/agent-entrypoint"]

FROM runtime-base AS judge
LABEL org.webviewbench.image-role="judge"
ENTRYPOINT ["/usr/local/bin/judge-entrypoint"]

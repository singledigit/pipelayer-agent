# ── Builder stage ────────────────────────────────────────────────
FROM python:3.11-slim AS builder

RUN apt-get update && apt-get install -y --no-install-recommends \
    curl xz-utils \
    && rm -rf /var/lib/apt/lists/*

# Node.js 20 — standalone binary
RUN ARCH=$(uname -m | sed 's/aarch64/arm64/' | sed 's/x86_64/x64/') \
    && curl -sL "https://nodejs.org/dist/v20.19.2/node-v20.19.2-linux-${ARCH}.tar.xz" \
    | tar -xJ --strip-components=1 -C /usr/local

# Python deps + awscli via pip (shares Python runtime, ~30MB vs 250MB standalone)
COPY requirements.txt /tmp/
RUN pip install --no-cache-dir --prefix=/opt/python \
    -r /tmp/requirements.txt \
    awscli

# ── Final stage ─────────────────────────────────────────────────
FROM python:3.11-slim

RUN apt-get update && apt-get install -y --no-install-recommends \
    git openssh-client curl \
    && rm -rf /var/lib/apt/lists/*

# Python packages (includes awscli) — surgical copy to avoid clobbering node_modules
COPY --from=builder /opt/python/lib/python3.11/site-packages /usr/local/lib/python3.11/site-packages
COPY --from=builder /opt/python/bin /opt/python-bin

# Node.js
COPY --from=builder /usr/local/bin/node /usr/local/bin/node
COPY --from=builder /usr/local/lib/node_modules /usr/local/lib/node_modules
RUN ln -s ../lib/node_modules/npm/bin/npm-cli.js /usr/local/bin/npm \
    && ln -s ../lib/node_modules/npm/bin/npx-cli.js /usr/local/bin/npx

# Link Python scripts (uvicorn, aws) into PATH
RUN ln -sf /opt/python-bin/uvicorn /usr/local/bin/uvicorn \
    && ln -sf /opt/python-bin/aws /usr/local/bin/aws

WORKDIR /app
COPY pipelayer_agent/ pipelayer_agent/

ENV CLAUDE_CODE_USE_BEDROCK=1
ENV WORKSPACE=/tmp/pipelayer

EXPOSE 8080
CMD ["uvicorn", "pipelayer_agent.main:app", "--host", "0.0.0.0", "--port", "8080"]

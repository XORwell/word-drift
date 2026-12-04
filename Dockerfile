# syntax=docker/dockerfile:1
FROM python:3.12-slim

WORKDIR /app

# git is needed to fetch Trails from source.
RUN apt-get update && apt-get install -y --no-install-recommends git ca-certificates \
    && rm -rf /var/lib/apt/lists/*

# Trails is not on PyPI; it is installed from its git repository. The package
# lives in the `python/` subdirectory and builds with setuptools (pure Python:
# the kernel uses the pyoxigraph backend, so no Rust toolchain is needed).
#
# TRAILS_PIN is the commit, tag or branch word-drift is built against. It must
# lie in the range declared in trails_compat.py: trails_compat.enforce()
# refuses to start the app in production otherwise.
#
# Two sources:
#   1. The repository at TRAILS_PUBLIC_REF (default github.com/XORwell/trails).
#      While that repository is private, the build needs a read token, passed
#      as a BuildKit secret so it is never written to an image layer:
#
#        DOCKER_BUILDKIT=1 docker build \
#            --secret id=git_token,src=<(printf %s "$GIT_TOKEN") -t word-drift .
#
#   2. Another mirror: set TRAILS_GIT_URL to its `git+https://…` URL (without
#      credentials) and pass the token for it as the same secret.
ARG TRAILS_PIN=144620c
ARG TRAILS_GIT_URL=
ARG TRAILS_PUBLIC_REF=git+https://github.com/XORwell/trails.git@${TRAILS_PIN}#subdirectory=python
# The token is handed to git through a credential helper that reads the secret
# file. It is never part of a URL: pip prints the URLs it clones, and a token
# in the URL would end up in the build log.
RUN --mount=type=secret,id=git_token,target=/run/secrets/git_token,required=false \
    export GIT_TERMINAL_PROMPT=0; \
    if [ -s /run/secrets/git_token ]; then \
        export GIT_CONFIG_COUNT=1 \
               GIT_CONFIG_KEY_0=credential.helper \
               GIT_CONFIG_VALUE_0='!f() { echo username=oauth2; echo "password=$(cat /run/secrets/git_token)"; }; f'; \
    fi; \
    if [ -n "${TRAILS_GIT_URL}" ]; then \
        # Clone with some history so a commit that is not a branch tip can be
        # checked out, then install from the checkout's python/ directory.
        git clone --depth 50 "${TRAILS_GIT_URL#git+}" /tmp/trails-src && \
        cd /tmp/trails-src && git checkout -q "${TRAILS_PIN}" && \
        pip install --no-cache-dir "trails[http] @ file:///tmp/trails-src/python" && \
        cd / && rm -rf /tmp/trails-src; \
    else \
        pip install --no-cache-dir "trails[http] @ ${TRAILS_PUBLIC_REF}"; \
    fi

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY . .

# The files behind the downloads page are build products, not part of the repo.
RUN python scripts/export-downloads.py

# The app only reads its sources; run it without root.
RUN useradd --system --no-create-home worddrift
USER worddrift

ENV HOST=0.0.0.0 \
    PORT=8080 \
    TRAILS_ENV=production

EXPOSE 8080

# Loading the sources takes about 5 s before the port opens.
HEALTHCHECK --interval=30s --timeout=10s --start-period=60s --retries=3 \
    CMD ["python", "-c", "import os, urllib.request; urllib.request.urlopen('http://127.0.0.1:%s/api/health' % os.environ.get('PORT', '8080'), timeout=5)"]

CMD ["python", "app.py"]

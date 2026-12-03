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
# While that repository is private, the build needs a read token, passed as a
# BuildKit secret so it is never written to an image layer:
#
#   DOCKER_BUILDKIT=1 docker build \
#       --secret id=git_token,src=<(printf %s "$GIT_TOKEN") -t word-drift .
#
# Without the secret the build uses TRAILS_REF as is and fails if the
# repository cannot be read. Pin TRAILS_REF to a commit for reproducible builds:
#   --build-arg TRAILS_REF=git+https://github.com/XORwell/trails.git@<commit>#subdirectory=python
ARG TRAILS_REF=git+https://github.com/XORwell/trails.git#subdirectory=python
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
    pip install --no-cache-dir "trails[http] @ ${TRAILS_REF}"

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

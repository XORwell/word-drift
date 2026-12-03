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
RUN --mount=type=secret,id=git_token \
    TOKEN="$(cat /run/secrets/git_token 2>/dev/null || true)"; \
    if [ -n "$TOKEN" ]; then \
        REF="$(printf %s "$TRAILS_REF" | sed "s#https://#https://oauth2:${TOKEN}@#")"; \
    else \
        REF="$TRAILS_REF"; \
    fi; \
    pip install --no-cache-dir "trails[http] @ ${REF}"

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

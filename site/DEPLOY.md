# WORD-DRIFT: deploying the static site

`site/` is self-contained. The explorer loads `graph-core.json`,
`graph-detail.json` and `trigger-coords.json` by relative path, so it runs
from any static host and under a sub-path. No backend is needed.

## Before you deploy: refresh the data snapshot

`graph-core.json` and `graph-detail.json` are build products of the Turtle
sources. Nothing rebuilds them on deploy. After a change to `ontology/`,
`examples/`, `data/` or `graph_builder.py`:

```bash
make export           # rewrites site/graph-core.json and site/graph-detail.json
make check-snapshot   # exits 1 if they are out of date
```

Both need the Trails framework installed (see the README). Commit the result.

The files behind the downloads page (`site/downloads/`: claims ledger, CSV
tables, RDF dumps) are build products too, but they are not committed. Both
deploy paths below build them with `scripts/export-downloads.py`, which needs
rdflib only. For a local preview run `make downloads` once.

## Local preview

```bash
python -m http.server 8000 -d site
# Open: http://localhost:8000
```

Opening the files via `file://` does not work, because the explorer fetches
its data.

## GitHub Pages

`.github/workflows/pages.yml` publishes `site/` on every push to `main` that
touches `site/` or the Turtle sources. It first runs
`scripts/set-hosting.py --target github`, so the privacy page
(`datenschutz.html`) names GitHub as the host regardless of what is committed,
and then builds the download files.

## Own server

```bash
WORDDRIFT_DEST=user@host:/var/www/word-drift ./scripts/deploy-selfhost.sh
```

The script switches the privacy page to the self-hosted wording
(`scripts/set-hosting.py --target selfhost`), builds the download files and
then syncs `site/` with rsync. Without a destination it stops before the sync
and prints the command.

This path is manual on purpose: do not automate it. Publishing to a public URL
needs the maintainer's approval.

To run the live API instead of the static files, see "Running it on a public
host" in the README.

### nginx

Copy the `site/` directory to the server:

```bash
rsync -av site/ user@your-server:/var/www/word-drift/
```

Minimal nginx vhost:

```nginx
server {
    listen 80;
    server_name word-drift.yourdomain.de;

    root /var/www/word-drift;
    index index.html;

    location / {
        try_files $uri $uri/ =404;
    }

    # Correct MIME types for JSON data
    location ~* \.json$ {
        add_header Content-Type application/json;
    }

    # Optional: redirect HTTP -> HTTPS (add after certbot)
    # return 301 https://$host$request_uri;
}
```

---

### Caddy

Sample Caddyfile snippet. Place `site/` at `/var/www/word-drift`:

```caddyfile
word-drift.yourdomain.de {
    root * /var/www/word-drift
    file_server

    # Serve the JSON data with correct headers
    @json {
        path *.json
    }
    header @json Content-Type application/json

    # Optional: compress text assets
    encode gzip
}
```

Reload with:

```bash
caddy reload --config /etc/caddy/Caddyfile
```

Caddy obtains and renews TLS certificates automatically via Let's Encrypt.
No additional certbot setup required.

---

## Deployment checklist

- [ ] `make check-snapshot` passes
- [ ] The privacy page names the right host (`python scripts/set-hosting.py --check`)
- [ ] `explore.html` loads `graph-core.json` (relative URL, same directory)
- [ ] No 404s on `assets/` or the JSON files in the browser's network panel
- [ ] The buttons on `downloads.html` deliver files
- [ ] Local preview works: `python -m http.server 8000 -d site`

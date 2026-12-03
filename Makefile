.PHONY: install install-dev run test validate export check-snapshot downloads \
        docker-build docker-up docker-logs clean

PYTHON ?= python3
PORT ?= 8080
# Where to get Trails from: a pip requirement or a local checkout path.
# Example: make install TRAILS=../trails/python
TRAILS ?= git+https://github.com/XORwell/trails.git\#subdirectory=python

install:
	@case "$(TRAILS)" in \
	  git+*) $(PYTHON) -m pip install "trails[http] @ $(TRAILS)" ;; \
	  *)     $(PYTHON) -m pip install -e "$(TRAILS)[http]" ;; \
	esac
	$(PYTHON) -m pip install -r requirements.txt

install-dev: install
	$(PYTHON) -m pip install -r requirements-dev.txt

# Serves on 127.0.0.1 unless HOST is set.
run:
	PORT=$(PORT) $(PYTHON) app.py

test:
	$(PYTHON) -m pytest

# SHACL conformance and lint of the Turtle sources; fails on a subject
# that carries two values where one is expected.
validate:
	$(PYTHON) scripts/check-data.py

# Rebuild site/graph-core.json and site/graph-detail.json (the GitHub Pages data).
export:
	$(PYTHON) scripts/export-static.py

check-snapshot:
	$(PYTHON) scripts/export-static.py --check

# Write the files offered on the downloads page into site/downloads/ (not
# committed; the Pages workflow and deploy-selfhost.sh run this as well).
# Needs rdflib only.
downloads:
	$(PYTHON) scripts/export-downloads.py

docker-build:
	docker compose build

docker-up:
	docker compose up -d

docker-logs:
	docker compose logs -f word-drift

clean:
	rm -rf __pycache__ */__pycache__ .pytest_cache

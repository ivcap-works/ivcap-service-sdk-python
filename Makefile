
ROOT_DIR:=$(shell dirname $(realpath $(firstword $(MAKEFILE_LIST))))
SRC_DIR:=${ROOT_DIR}/src

.PHONY: help build publish test lint typecheck fmt format check add-license check-agents clean docs docs-serve docs-clean

help:
	@echo "Targets:"
	@echo "  make setup       - Setup poetry, venv, and install all dependencies"
	@echo "  make build       - Build wheel/sdist (includes license header check)"
	@echo "  make publish     - Publish package via Poetry (requires configured credentials)"
	@echo "  make test        - Run tests"
	@echo "  make lint        - Run ruff checks"
	@echo "  make typecheck   - Run pyright type checking"
	@echo "  make fmt         - Format code with ruff"
	@echo "  make check       - Lint + tests"
	@echo "  make add-license - Ensure license headers are present"
	@echo "  make check-agents - Verify packaged AGENTS.md copies match the root AGENTS.md"
	@echo "  make docs        - Build documentation"
	@echo "  make docs-serve  - Serve documentation locally (auto-selects free port)"
	@echo "  make docs-clean  - Clean built documentation"
	@echo "  make clean       - Remove build artifacts + caches"

setup:
	poetry config virtualenvs.in-project true --local
	poetry install

build: add-license
	cd ${ROOT_DIR}
	rm -rf ${ROOT_DIR}/dist/*
	cp ${ROOT_DIR}/AGENTS.md ${ROOT_DIR}/ivcap_service/AGENTS.md
	poetry build
	$(MAKE) check-agents

# Verify the packaged AGENTS.md copies match the root AGENTS.md
check-agents:
	@cmp -s ${ROOT_DIR}/AGENTS.md ${ROOT_DIR}/ivcap_service/AGENTS.md || { echo "ERROR: ivcap_service/AGENTS.md is stale (run make build)"; exit 1; }
	@unzip -p ${ROOT_DIR}/dist/*.whl ivcap_service/AGENTS.md | cmp -s - ${ROOT_DIR}/AGENTS.md || { echo "ERROR: AGENTS.md in wheel differs from root AGENTS.md"; exit 1; }
	@tar -xzOf ${ROOT_DIR}/dist/*.tar.gz "$$(tar -tzf ${ROOT_DIR}/dist/*.tar.gz | grep '/ivcap_service/AGENTS.md$$')" | cmp -s - ${ROOT_DIR}/AGENTS.md || { echo "ERROR: AGENTS.md in sdist differs from root AGENTS.md"; exit 1; }
	@echo "AGENTS.md copies verified (package, wheel, sdist)"

# https://www.digitalocean.com/community/tutorials/how-to-publish-python-packages-to-pypi-using-poetry-on-ubuntu-22-04
publish: build
	poetry publish

test:
	poetry run pytest ${ROOT_DIR}/tests/ --cov=ivcap_service --cov-report=xml

lint:
	poetry run poe lint

typecheck:
	poetry run poe typecheck

fmt format:
	poetry run poe format

check: lint typecheck test

add-license:
	poetry run licenseheaders -t .license.tmpl -y $(shell date +%Y) -f ivcap_service/*.py -f tests/*.py

clean:
	rm -rf *.egg-info
	rm -rf dist
	find ${ROOT_DIR} -name __pycache__ | xargs rm -r

docs:
	@echo "Building documentation..."
	poetry run poe docs

docs-serve:
	@$(eval PORT := $(shell python3 -c "import socket; s=socket.socket(); s.bind(('',0)); p=s.getsockname()[1]; s.close(); print(p)"))
	@echo "Serving documentation at http://localhost:$(PORT)"
	cd docs && poetry run mkdocs serve --dev-addr localhost:$(PORT)

docs-clean:
	@echo "Cleaning documentation..."
	poetry run poe docs-clean

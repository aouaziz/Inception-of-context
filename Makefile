# Inception-of-Context commands. `make` with no argument shows this list.
#
#   make up     start everything (first run: builds the image, pulls the LLM)
#   make down   stop everything; the index and the LLM weights stay
#
# Docker is the normal way. The "local-" targets do the same without Docker, for
# a machine that only has Python.
#
# Override a value from the command line:
#   make search Q="where is the retry logic?"
#   make ask Q="how are notes saved to disk?" K=5
#   make index TARGET=/repo/p1
#   IOC_WATCH_MODE=polling make up   # force polling (for network mounts / demo)

COMPOSE ?= docker compose
TARGET  ?= /repo
DATA    ?= /data
Q       ?= how does the watcher notice a changed file?

# Docker starts the services without a host bind-mount for the data: the index
# lives in the named volume `chroma_data`, and `down -v` is enough to remove it.

export IOC_WATCH_MODE ?= auto
# The container user must own the files the server writes in ./target (Part 3)
# as YOU on the host. docker-compose.yml passes UID/GID as build args.
#   normal Docker:   the container uses your own id (id -u / id -g)
#   rootless Docker: container root (0) IS your host user, unprivileged on the
#                    host; any other id inside maps to a stranger. So: 0.
ROOTLESS := $(shell docker info -f '{{.SecurityOptions}}' 2>/dev/null | grep -q rootless && echo yes)
ifeq ($(ROOTLESS),yes)
export UID := 0
export GID := 0
else
export UID := $(shell id -u)
export GID := $(shell id -g)
endif

LLM_MODEL   ?= qwen2.5:3b
CODER_MODEL ?= qwen2.5-coder:3b
K         ?= 5
N         ?= 3

.DEFAULT_GOAL := help

.PHONY: help build up up-p1 down index rebuild search logs shell clean model \
        ask context patch test-p3 local-index local-search local-serve local-serve-p2 local-serve-p3

help:  ## show this list
	@grep -hE '^[a-z][a-z0-9-]*:.*## ' $(MAKEFILE_LIST) | sed -E 's/^([a-z0-9-]*):[^#]*## /\1 -- /'

# -- Docker ---------------------------------------------------------------

build:  ## build the image (about 570 MB), then delete this project's old untagged images
	$(COMPOSE) build
	docker image prune -f --filter label=project=inception-of-context

up:  ## start everything: LLM (pulled the first time) + server + watcher, dashboard at http://localhost:8000
	$(COMPOSE) stop page
	$(MAKE) --no-print-directory model
	$(COMPOSE) up -d --build api
	docker image prune -f --filter label=project=inception-of-context
	@echo "dashboard: http://localhost:8000"

up-p1:  ## Part 1 only: server + watcher + Overview page, no LLM
	$(COMPOSE) stop api
	$(COMPOSE) up -d --build page

down:  ## stop everything; the index and the LLM weights (volumes) stay
	$(COMPOSE) down

index:  ## build or update the index of /repo
	$(COMPOSE) run --rm index python p1/index.py $(TARGET) --data-dir $(DATA)

rebuild:  ## delete the rows and index every file again
	$(COMPOSE) run --rm index python p1/index.py $(TARGET) --data-dir $(DATA) --rebuild

search:  ## ask a question (Q="...")
	$(COMPOSE) run --rm search python p1/search.py "$(Q)" --data-dir $(DATA)

logs:  ## follow the server log (startup reconcile, watcher activity, requests)
	$(COMPOSE) logs -f api page

shell:  ## open a shell inside the image
	$(COMPOSE) run --rm --entrypoint sh index

clean:  ## stop everything and delete the volumes: the index AND the LLM weights (make model again)
	$(COMPOSE) down -v

# -- Part 2: Architect API + local LLM -------------------------------------
# `make up` runs one server process: Part 1 (indexer, watcher, Overview) +
# Part 2 routes. It replaces "page" on port 8000 (never both: two Chroma clients).

model:  ## pull both LLMs once into the ollama_models volume (about 1.9 GB each); `make up` does it for you
	$(COMPOSE) up -d ollama
	$(COMPOSE) exec ollama sh -c 'ollama list | grep -q "^$(LLM_MODEL) " || ollama pull $(LLM_MODEL)'
	$(COMPOSE) exec ollama sh -c 'ollama list | grep -q "^$(CODER_MODEL) " || ollama pull $(CODER_MODEL)'

ask:  ## Part 2: ask a question, answer + ranked sources (Q="..." K=5)
	$(COMPOSE) exec api python p2/cli.py ask "$(Q)" -k $(K)

context:  ## Part 2: only the ranked chunks, no LLM (Q="..." K=5)
	$(COMPOSE) exec api python p2/cli.py context "$(Q)" -k $(K)

patch:  ## Part 3: run the patch loop on target/ (I="..." K=5 N=3)
	$(COMPOSE) exec api python p3/cli.py "$(I)" -k $(K) -n $(N)

test-p3:  ## Part 3: loop tests with a fake model, on a temp copy of target/ (no Ollama)
	$(COMPOSE) run --rm --no-deps -e PYTHONPATH=/app/p1:/app/p2:/app/p3 index python p3/test_loop.py

# -- no Docker ------------------------------------------------------------
# Needs: pip install -r p1/requirements.txt
# PYTHONPATH=p1 lets the modules import each other.

local-index:  ## same as index, without Docker
	IOC_EMBED_BACKEND=onnx PYTHONPATH=p1 python3 p1/index.py target --data-dir data -x data

local-search:  ## same as search, without Docker
	IOC_EMBED_BACKEND=onnx PYTHONPATH=p1 python3 p1/search.py "$(Q)" --data-dir data

local-serve:  ## same as up, without Docker (server + watcher in one process)
	IOC_EMBED_BACKEND=onnx IOC_TARGET=target IOC_DATA_DIR=data PYTHONPATH=p1 python3 -m uvicorn serve:app --host 127.0.0.1 --port 8000

local-serve-p2:  ## same as up, without Docker (needs: pip install -r p2/requirements.txt, and Ollama on localhost)
	IOC_EMBED_BACKEND=onnx IOC_TARGET=target IOC_DATA_DIR=data IOC_OLLAMA_URL=http://localhost:11434 PYTHONPATH=p1:p2 python3 -m uvicorn server:app --host 127.0.0.1 --port 8000

local-serve-p3:  ## same as up (Parts 1+2+3), without Docker (needs: pip install -r p2/ and p3/requirements.txt, Ollama on localhost)
	IOC_EMBED_BACKEND=onnx IOC_TARGET=target IOC_DATA_DIR=data IOC_OLLAMA_URL=http://localhost:11434 PYTHONPATH=p1:p2:p3 python3 -m uvicorn app:app --app-dir p3 --host 127.0.0.1 --port 8000

# Part 1 and Part 2 commands. `make` with no argument shows this list.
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
# lives in the named volume `chroma_data`, so there are no UID permission
# problems and `down -v` is enough to remove it.

export IOC_WATCH_MODE ?= auto

.DEFAULT_GOAL := help

.PHONY: help build up down index rebuild search logs shell clean \
        local-index local-search local-serve \
        model up-p2 ask context logs-p2 local-serve-p2

help:  ## show this list
	@grep -hE '^[a-z][a-z0-9-]*:.*## ' $(MAKEFILE_LIST) | sed -E 's/^([a-z0-9-]*):[^#]*## /\1 -- /'

# -- Docker ---------------------------------------------------------------

build:  ## build the image (about 570 MB), then delete this project's old untagged images
	$(COMPOSE) build
	docker image prune -f --filter label=project=inception-of-context

up:  ## start the combined server + watcher + Overview page at http://localhost:8000
	$(COMPOSE) up -d page

down:  ## stop the page; the chroma_data volume stays
	$(COMPOSE) down

index:  ## build or update the index of /repo
	$(COMPOSE) run --rm index python p1/index.py $(TARGET) --data-dir $(DATA)

rebuild:  ## delete the rows and index every file again
	$(COMPOSE) run --rm index python p1/index.py $(TARGET) --data-dir $(DATA) --rebuild

search:  ## ask a question (Q="...")
	$(COMPOSE) run --rm search python p1/search.py "$(Q)" --data-dir $(DATA)

logs:  ## follow the page log (startup reconcile, watcher activity)
	$(COMPOSE) logs -f page

shell:  ## open a shell inside the image
	$(COMPOSE) run --rm --entrypoint sh index

clean:  ## stop everything and delete the volumes: the index AND the LLM weights (make model again)
	$(COMPOSE) down -v

# -- Part 2: Architect API + local LLM -------------------------------------
# One server process: Part 1 (indexer, watcher, Overview) + Part 2 routes.
# It replaces "page" on port 8000; never run both (two Chroma clients).

LLM_MODEL ?= qwen2.5:3b
K         ?= 5

model:  ## Part 2: pull the LLM once into the ollama_models volume (about 1.9 GB)
	$(COMPOSE) up -d ollama
	$(COMPOSE) exec ollama sh -c 'ollama list | grep -q "^$(LLM_MODEL) " || ollama pull $(LLM_MODEL)'

up-p2:  ## Part 2: start ollama + the API server, dashboard at http://localhost:8000
	$(COMPOSE) stop page
	$(COMPOSE) up -d --build ollama api
	docker image prune -f --filter label=project=inception-of-context

ask:  ## Part 2: ask a question, answer + ranked sources (Q="..." K=5)
	$(COMPOSE) exec api python p2/cli.py ask "$(Q)" -k $(K)

context:  ## Part 2: only the ranked chunks, no LLM (Q="..." K=5)
	$(COMPOSE) exec api python p2/cli.py context "$(Q)" -k $(K)

logs-p2:  ## Part 2: follow the API server log
	$(COMPOSE) logs -f api

# -- no Docker ------------------------------------------------------------
# Needs: pip install -r p1/requirements.txt
# PYTHONPATH=p1 lets the modules import each other.

local-index:  ## same as index, without Docker
	IOC_EMBED_BACKEND=onnx PYTHONPATH=p1 python3 p1/index.py target --data-dir data -x data

local-search:  ## same as search, without Docker
	IOC_EMBED_BACKEND=onnx PYTHONPATH=p1 python3 p1/search.py "$(Q)" --data-dir data

local-serve:  ## same as up, without Docker (server + watcher in one process)
	IOC_EMBED_BACKEND=onnx IOC_TARGET=target IOC_DATA_DIR=data PYTHONPATH=p1 python3 -m uvicorn serve:app --host 127.0.0.1 --port 8000

local-serve-p2:  ## same as up-p2, without Docker (needs: pip install -r p2/requirements.txt, and Ollama on localhost)
	IOC_EMBED_BACKEND=onnx IOC_TARGET=target IOC_DATA_DIR=data IOC_OLLAMA_URL=http://localhost:11434 PYTHONPATH=p1:p2 python3 -m uvicorn server:app --host 127.0.0.1 --port 8000

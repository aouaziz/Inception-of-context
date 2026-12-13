# Part 1 commands. `make` with no argument shows this list.
#
# Docker is the normal way. The "local-" targets do the same without Docker, for
# a machine that only has Python.
#
# Override a value from the command line:
#   make search Q="where is the retry logic?"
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
        local-index local-search local-serve

help:  ## show this list
	@grep -hE '^[a-z][a-z-]*:.*## ' $(MAKEFILE_LIST) | sed -E 's/^(.*):[^#]*## /\1 -- /'

# -- Docker ---------------------------------------------------------------

build:  ## build the image (one time, about 800 MB)
	$(COMPOSE) build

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

clean:  ## stop everything and delete the index (the chroma_data volume is gone)
	$(COMPOSE) down -v

# -- no Docker ------------------------------------------------------------
# Needs: pip install -r p1/requirements.txt
# PYTHONPATH=p1 lets the modules import each other.

local-index:  ## same as index, without Docker
	IOC_EMBED_BACKEND=onnx PYTHONPATH=p1 python3 p1/index.py target --data-dir data -x data

local-search:  ## same as search, without Docker
	IOC_EMBED_BACKEND=onnx PYTHONPATH=p1 python3 p1/search.py "$(Q)" --data-dir data

local-serve:  ## same as up, without Docker (server + watcher in one process)
	IOC_EMBED_BACKEND=onnx IOC_TARGET=target IOC_DATA_DIR=data PYTHONPATH=p1 python3 -m uvicorn serve:app --host 127.0.0.1 --port 8000

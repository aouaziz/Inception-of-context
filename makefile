# Part 1 commands. `make` with no argument shows this list.
#
# Docker is the normal way. The "local-" targets do the same without Docker, for
# a machine that only has Python.
#
# Override a value from the command line:
#   make search Q="where is the retry logic?"
#   make index TARGET=/repo/p1

COMPOSE ?= docker compose
TARGET  ?= /repo
DATA    ?= /data
Q       ?= how does the watcher notice a changed file?

# The index must never contain itself, so /repo/data is always excluded.
SKIP    ?= -x /repo/data

# Docker starts each service with YOUR user id and group id, not with the id
# 1000 that is inside the image. Why: ./data on the host belongs to you, and a
# container user with another id cannot write there (PermissionError).
export IOC_UID := $(shell id -u)
export IOC_GID := $(shell id -g)

.DEFAULT_GOAL := help

.PHONY: help build up down index rebuild search watch logs shell clean \
        local-index local-search local-page

help:  ## show this list
	@grep -hE '^[a-z][a-z-]*:.*## ' $(MAKEFILE_LIST) | sed -E 's/^(.*):[^#]*## /\1 -- /'

# -- Docker ---------------------------------------------------------------

build:  ## build the image (one time, about 300 MB)
	$(COMPOSE) build

up:  ## start the Overview page at http://localhost:8000
	$(COMPOSE) up -d page

down:  ## stop the page; ./data stays
	$(COMPOSE) down

index:  ## build or update the index of /repo
	$(COMPOSE) run --rm index python p1/index.py $(TARGET) --data-dir $(DATA) $(SKIP)

rebuild:  ## delete the rows and index every file again
	$(COMPOSE) run --rm index python p1/index.py $(TARGET) --data-dir $(DATA) $(SKIP) --rebuild

search:  ## ask a question (Q="...")
	$(COMPOSE) run --rm search python p1/search.py "$(Q)" --data-dir $(DATA)

watch:  ## re-index while you edit, until Ctrl-C
	$(COMPOSE) --profile watch up watch

logs:  ## follow the page log
	$(COMPOSE) logs -f page

shell:  ## open a shell inside the image
	$(COMPOSE) run --rm --entrypoint sh index

clean:  ## stop everything and delete ./data (the index is gone)
	$(COMPOSE) down -v
	rm -rf ./data

# -- no Docker ------------------------------------------------------------
# Needs: pip install -r p1/requirements.txt
# PYTHONPATH=p1 lets the modules import each other.

local-index:  ## same as index, without Docker
	IOC_EMBED_BACKEND=onnx PYTHONPATH=p1 python3 p1/index.py . --data-dir data -x data

local-search:  ## same as search, without Docker
	IOC_EMBED_BACKEND=onnx PYTHONPATH=p1 python3 p1/search.py "$(Q)" --data-dir data

local-page:  ## same as up, without Docker
	IOC_EMBED_BACKEND=onnx PYTHONPATH=p1 python3 p1/serve.py --data-dir data

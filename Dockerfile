# The Inception-of-Context image: Part 1 (indexer, search, watcher, Overview)
# and Part 2 (Architect API, dashboard). The LLM is NOT in here: it runs in the
# official ollama image (see docker-compose.yml).
#
# Two stages:
#
#   build   installs the packages into /venv and downloads the embedding model
#   final   a clean python:3.12-slim with only /venv, the model and our code
#
# Fast rebuilds: the slow layers (packages, model) depend only on the two
# requirements files. Our code is copied last, so editing a .py file rebuilds
# two small COPY layers in seconds: no pip install, no model download.
#
# Small image:
#   - ONNX MiniLM (about 90 MB) instead of PyTorch (about 2 GB): same 384 numbers.
#   - Only the extracted model files are kept, not the .tar.gz they came from.
#   - No pip in the final image (it only installs, it never runs here).
#   - No `kubernetes` package (120 MB): chromadb lists it, but only Chroma's
#     distributed (cluster) mode imports it. PersistentClient never does.
#
# Build:  make build      (or: docker compose build)
# Run:    make up         (Part 1)   /   make up-p2   (Part 2)

# -- stage 1: build -----------------------------------------------------------
FROM python:3.12-slim AS build

ENV PIP_DISABLE_PIP_VERSION_CHECK=1 \
    PATH=/venv/bin:$PATH

# A virtualenv is one folder: easy to copy into the final stage in one piece.
RUN python -m venv /venv

# chromadb (brings onnxruntime and numpy), fastapi, uvicorn, watchdog (Part 1)
# and rank_bm25 (Part 2). The cache mount keeps downloaded wheels between
# builds, outside the image: a changed requirements file does not download
# everything again.
COPY p1/requirements.txt /tmp/p1-requirements.txt
COPY p2/requirements.txt /tmp/p2-requirements.txt
RUN --mount=type=cache,target=/root/.cache/pip \
    pip install -r /tmp/p1-requirements.txt -r /tmp/p2-requirements.txt \
 && pip uninstall -y kubernetes pip

# Download the model once, now, at build time. After this the container needs
# no network. The build fails here, not at demo time, if the download is broken.
# Chroma only downloads again when the extracted files are missing, so the
# archive can go.
RUN python -c "from chromadb.utils.embedding_functions import ONNXMiniLM_L6_V2 as M; M()(['warm up'])" \
 && rm /root/.cache/chroma/onnx_models/all-MiniLM-L6-v2/onnx.tar.gz

# -- stage 2: final -------------------------------------------------------------
FROM python:3.12-slim

# The label lets `make build` delete this project's old untagged images, and
# only those.
LABEL project=inception-of-context

# PYTHONUNBUFFERED: log lines show up at once, not only when a buffer is full.
# IOC_EMBED_BACKEND: the light backend, fixed in the image. Do not mix backends
# on one index; the manifest remembers which model made the rows.
ENV PYTHONUNBUFFERED=1 \
    IOC_EMBED_BACKEND=onnx \
    HOME=/home/ioc \
    PATH=/venv/bin:$PATH

# Run as a normal user. A container that writes files does not need to be root.
# /data holds the Chroma folder and the manifest; /repo is the code to index.
RUN useradd --create-home --home-dir /home/ioc ioc \
 && mkdir -p /data /repo \
 && chown ioc:ioc /data /repo

# Packages and model from stage 1. The files keep their read-for-all mode, so a
# container started with another uid (compose "user:") can still read the model.
COPY --from=build /venv /venv
COPY --from=build --chown=ioc:ioc /root/.cache/chroma /home/ioc/.cache/chroma

# Our code last: it is the only part that changes often.
WORKDIR /app
COPY --chown=ioc:ioc p1/ ./p1/
COPY --chown=ioc:ioc p2/ ./p2/

USER ioc
VOLUME ["/data"]
EXPOSE 8000

# Default job: the Part 1 server + watcher. The compose "api" service runs the
# Part 2 server (server:app in p2) from the same image instead.
CMD ["uvicorn", "serve:app", "--app-dir", "p1", "--host", "0.0.0.0", "--port", "8000"]

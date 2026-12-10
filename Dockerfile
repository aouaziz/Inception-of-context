# Part 1 image: one small image that holds the indexer, the search, the watcher
# and the Overview page.
#
# Size choice: the ONNX copy of MiniLM (about 80 MB) instead of PyTorch (about
# 2 GB). Same model, same 384 numbers, much smaller image. That is the whole
# reason this image is around 200 MB and not 2.5 GB.
#
# Build:  docker compose build     (or: docker build -t ioc-part1 .)
# Run:    docker compose up -d page

FROM python:3.12-slim

# PYTHONUNBUFFERED: log lines show up at once, not only when a buffer is full.
# IOC_EMBED_BACKEND: the light backend, fixed in the image. Do not mix backends
# on one index; the manifest remembers which model made the rows.
ENV PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    IOC_EMBED_BACKEND=onnx \
    HOME=/home/ioc

WORKDIR /app

# chromadb brings onnxruntime and numpy with it, so one install line is enough.
# No sentence-transformers here: that would pull PyTorch (about 2 GB).
RUN pip install "chromadb>=1.0"

COPY p1/ ./p1/

# Run as a normal user. A container that writes files does not need to be root.
# /data holds the Chroma folder and the manifest; /repo is the code to index.
RUN useradd --create-home --home-dir /home/ioc ioc \
 && mkdir -p /data /repo \
 && chown -R ioc:ioc /app /data /repo
USER ioc
# compose can run this image as your own user instead (see the "user:" line).
# Then uid 1000 is not the one that runs, but it must still read the baked
# model in /home/ioc. a+rX = read for all, and descend into folders.
RUN chmod -R a+rX /home/ioc

# Download the model once, now, at build time. After this the container needs no
# network: the file is in ~/.cache inside the image. The build fails here, not
# at demo time, if the download is broken.
RUN python -c "from chromadb.utils.embedding_functions import ONNXMiniLM_L6_V2 as M; M()(['warm up'])"

VOLUME ["/data"]
EXPOSE 8000

# Default job: build or update the index of the mounted repo.
CMD ["python", "p1/index.py", "/repo", "--data-dir", "/data"]

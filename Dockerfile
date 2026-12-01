# Built and pushed by brick-cicd-config's build-image Jenkins job (a
# reproducible rootless BuildKit build, multi-arch: the pod runs on brick2000,
# arm64): IMAGE=whitepatrick/ha-shopping, REF=<full commit>, TAG=<version>.
#
# The base image is pinned by digest and the dependencies come from
# poetry.lock. Bump the base deliberately, with the digest from:
#   docker buildx imagetools inspect python:3.11-slim-bookworm
ARG PYTHON=python:3.11-slim-bookworm@sha256:a36c24f9cbdf4fd0f52d67f0823eeac19c2028c637cecc392d97f980d4fec56b

# Poetry installs the locked dependencies into /venv; only /venv is kept.
FROM ${PYTHON} AS deps
ARG POETRY_VERSION=2.1.2
ENV PIP_DEFAULT_TIMEOUT=120 POETRY_NO_INTERACTION=1 VIRTUAL_ENV=/venv PATH=/venv/bin:$PATH
# One package at a time: the parallel installer races on the umask (wigle-sync).
ENV POETRY_INSTALLER_PARALLEL=false
RUN pip install --no-cache-dir "poetry==${POETRY_VERSION}"
WORKDIR /code
COPY pyproject.toml poetry.lock /code/
# Poetry leaves its clone of a git dependency in /venv/src, whose .git/index
# changes every build (and so the digest); the package itself is in site-packages.
RUN python -m venv --without-pip /venv && poetry install --no-root --only main && rm -rf /venv/src

FROM ${PYTHON}
COPY --from=deps /venv /venv
# Read-only root filesystem in the cluster, so no .pyc files.
ENV VIRTUAL_ENV=/venv PATH=/venv/bin:$PATH PYTHONPATH=/code PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
WORKDIR /code
COPY ha_shopping/ /code/ha_shopping/

USER 1000:1000
EXPOSE 8080
ENTRYPOINT ["python", "-m", "ha_shopping"]

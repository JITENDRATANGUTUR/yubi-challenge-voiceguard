# Pinned to an exact patch release. For byte-level reproducibility you can pin
# the digest too:  FROM python:3.12.8-slim-bookworm@sha256:<digest>
FROM python:3.12.8-slim-bookworm

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PYTHONHASHSEED=0 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    PYTHONPATH=/app/src

WORKDIR /app

# test-only deps, hash-locked (runtime needs nothing outside the stdlib)
COPY requirements.lock .
RUN pip install --require-hashes -r requirements.lock

COPY src ./src
COPY tests ./tests
COPY data ./data
COPY pyproject.toml ./

# Build fails if any invariant test fails.
RUN python -m pytest -q tests

ENTRYPOINT ["python", "-m", "voiceguard"]
CMD ["run", "--calls", "20000", "--seed", "2026", "--out", "/app/reports"]

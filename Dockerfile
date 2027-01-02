# Headless pymybot image. GUI/PySide6 is intentionally not installed.
# Build with agent support: docker build --build-arg EXTRAS=agent -t pymybot:agent .
FROM python:3.12-slim

ARG EXTRAS="compiler"
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1

WORKDIR /app

COPY pyproject.toml README.md LICENSE MANIFEST.in build_support.py ./
COPY pymybot ./pymybot
COPY formal ./formal
# Required by build_support.BuildPy for the packaged edge runtime.
COPY edge/host.c ./edge/
COPY edge/mcu ./edge/mcu
COPY docs/mt-edge/manifest.schema.json ./docs/mt-edge/
COPY skills ./skills
# robots/scripts/modules/prompts are migrated to dnfs and no longer shipped.

RUN if [ -n "$EXTRAS" ]; then pip install ".[$EXTRAS]"; else pip install .; fi

# The CLI is the container entry point; GUI entry is not meaningful here.
ENTRYPOINT ["pymybot", "--no-gui"]
CMD ["doctor"]

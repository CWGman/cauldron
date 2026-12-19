FROM debian:bookworm-slim

ENV PIP_BREAK_SYSTEM_PACKAGES=1

RUN apt-get update && apt-get install -y --no-install-recommends \
    ca-certificates curl gnupg git python3 python3-pip python3-venv \
  && curl -fsSL https://deb.nodesource.com/setup_22.x | bash - \
  && apt-get install -y --no-install-recommends nodejs \
  && rm -rf /var/lib/apt/lists/* \
  && pip3 install --no-cache-dir --break-system-packages ruff pytest

RUN ln -sf /usr/bin/python3 /usr/bin/python
RUN npm install -g @opencode/cli@2.4.3 && opencode --version
WORKDIR /workspace

RUN pip3 install --no-cache-dir --break-system-packages fastapi uvicorn sqlalchemy pydantic httpx python-multipart

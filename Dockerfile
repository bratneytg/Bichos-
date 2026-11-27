# Solo útil en Linux con `network_mode: host` (el descubrimiento ARP necesita ver tu LAN).
# En Windows/macOS ejecuta Bicho directamente: pip install -e . && bicho
FROM python:3.13-slim
RUN apt-get update && apt-get install -y --no-install-recommends iputils-ping && rm -rf /var/lib/apt/lists/*
WORKDIR /app
COPY pyproject.toml README.md ./
COPY src ./src
RUN pip install --no-cache-dir .
VOLUME /data
ENV BICHO_CONFIG=/data/bicho.toml
CMD ["bicho"]

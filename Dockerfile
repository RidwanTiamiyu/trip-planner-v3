FROM python:3.12-slim

# Java for R5 (r5py drives the R5 jar through JPype)
RUN apt-get update \
 && apt-get install -y --no-install-recommends openjdk-21-jre-headless libexpat1 curl \
 && rm -rf /var/lib/apt/lists/*

WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

# r5py config: JVM heap cap (the VM has 12 GB; leave room for Python + OS)
ARG R5_MAX_MEMORY=4G
RUN printf "max-memory: ${R5_MAX_MEMORY}\n" > /etc/r5py.yml

# Pre-fetch the R5 jar into the image so first boot doesn't need GitHub
RUN python -c "import r5py" 2>/dev/null || true

COPY app ./app
COPY scripts ./scripts
COPY data ./data

# TZ: Durham local time for logs; the app itself uses zoneinfo (routing.local_now), so this is belt and braces
ENV DATA_DIR=/app/data PORT=8050 TZ=America/New_York \
    JAVA_TOOL_OPTIONS="-Xms2g -XX:+AlwaysPreTouch"
EXPOSE 8050
HEALTHCHECK --interval=60s --timeout=10s --start-period=240s CMD curl -fs http://localhost:8050/ || exit 1

# 1 worker: the R5 network lives in one JVM; threads handle concurrent requests
CMD ["gunicorn", "--chdir", "app", "app:server", "--bind", "0.0.0.0:8050", "--workers", "1", "--threads", "4", "--timeout", "300"]

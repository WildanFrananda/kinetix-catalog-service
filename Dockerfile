FROM python:3.15-slim@sha256:b70a7fb3e60ceaf202ec9643be7d05cfddd334840ec58c54cda64242d743e41d AS builder

WORKDIR /app

RUN apt-get update && apt-get install -y --no-install-recommends \
    build-essential \
    libpq-dev \
    && rm -rf /var/lib/apt/lists/*

COPY requirements.txt .
RUN python -m venv /opt/venv \
    && /opt/venv/bin/pip install --no-cache-dir pip==26.3.1 \
    && /opt/venv/bin/pip install --no-cache-dir -r requirements.txt \
    && /opt/venv/bin/python -m pip uninstall -y pip

FROM python:3.15-slim@sha256:b70a7fb3e60ceaf202ec9643be7d05cfddd334840ec58c54cda64242d743e41d AS final

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PATH="/opt/venv/bin:${PATH}"

WORKDIR /app

RUN apt-get update \
    && apt-get upgrade -y --no-install-recommends \
    && rm -rf /var/lib/apt/lists/* \
    && /usr/local/bin/python -m pip uninstall -y pip

COPY --from=builder /opt/venv /opt/venv
COPY . .

ARG SERVICE_VERSION=
ENV KINETIX_SERVICE_VERSION=${SERVICE_VERSION}

RUN useradd --system --uid 10001 --create-home --shell /usr/sbin/nologin kinetix \
    && chown -R kinetix:kinetix /app
USER kinetix

EXPOSE 8000

HEALTHCHECK --interval=10s --timeout=5s --start-period=20s --retries=3 \
    CMD python -c "import urllib.request,sys; sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:8000/health/ready', timeout=4).status == 200 else 1)" || exit 1

CMD ["gunicorn", "config.wsgi:application", \
     "--bind=0.0.0.0:8000", "--workers=2", "--threads=4", "--worker-class=gthread", \
     "--timeout=30", "--access-logfile=-", "--error-logfile=-"]

FROM python:3.14-slim@sha256:656d12e70054d5fda18a045e2494c96701e9792dd1445f95b3d038df954f57e9 AS builder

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

FROM python:3.14-slim@sha256:656d12e70054d5fda18a045e2494c96701e9792dd1445f95b3d038df954f57e9 AS final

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

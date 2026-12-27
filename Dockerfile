FROM rust:1-slim-bookworm AS rust
RUN apt-get update && apt-get install -y --no-install-recommends python3-pip && rm -rf /var/lib/apt/lists/*
RUN pip install --break-system-packages "maturin>=1.7,<2"
WORKDIR /src
COPY adapter/rust_core .
# The wheel must match the Python version of the next stage.
COPY --from=python:3.13-slim-bookworm /usr/local /opt/python
RUN LD_LIBRARY_PATH=/opt/python/lib maturin build --release --interpreter /opt/python/bin/python3.13 --out /wheels

FROM python:3.13-slim-bookworm
ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1
WORKDIR /app
COPY requirements.txt .
COPY --from=rust /wheels /wheels
RUN pip install --no-cache-dir -r requirements.txt /wheels/*.whl && rm -r /wheels
COPY . .
RUN DJANGO_SECRET_KEY=build JWT_SECRET=build-only-value-with-32-characters DB_APP_PASSWORD=build \
    python manage.py collectstatic --noinput \
 && useradd --create-home app && mkdir -p /data/bank && chown app /data/bank
USER app
EXPOSE 8000
CMD ["gunicorn", "config.wsgi", "--bind", "0.0.0.0:8000", "--workers", "2", "--threads", "4", "--timeout", "600"]

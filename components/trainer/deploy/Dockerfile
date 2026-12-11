# Imagen del componente Trainer. Contexto de construcción: la raíz del repo.
ARG PYTHON_VERSION=3.9
FROM python:${PYTHON_VERSION}-slim

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONPATH=/app \
    ORQ_STORE_PATH=/data/store \
    ORQ_HTTP_HOST=0.0.0.0 \
    ORQ_HTTP_PORT=8000 \
    ORQ_TRAINER_LEGACY=/opt/legacy \
    TF_CPP_MIN_LOG_LEVEL=3

COPY shared/deploy/requirements.txt /tmp/shared_requirements.txt
COPY shared/deploy/requirements-heavy.txt /tmp/requirements-heavy.txt
COPY shared/deploy/constraints.txt /tmp/constraints.txt

# El paquete externo proporciona readers, utils y analyzers; se fija al mismo commit
# que usa Predictor y se instala sin sus dependencias transitivas.
# Usamos uv (más rápido que pip) para la instalación de dependencias.
RUN apt-get update \
    && apt-get install -y --no-install-recommends git build-essential \
    && pip install --no-cache-dir uv \
    && uv pip install --system --no-cache -c /tmp/constraints.txt -r /tmp/shared_requirements.txt \
    && uv pip install --system --no-cache -c /tmp/constraints.txt -r /tmp/requirements-heavy.txt \
    && uv pip install --system --no-cache -c /tmp/constraints.txt --no-deps \
         "git+https://github.com/Mcamargo85/support_modules.git@1d123266fb127069b752fad0bb79bd74c8fe3e7b" \
    && apt-get purge -y --auto-remove build-essential \
    && rm -rf /var/lib/apt/lists/* /tmp/requirements-heavy.txt /tmp/constraints.txt /tmp/shared_requirements.txt

RUN mkdir -p /data/store /app /opt/legacy
WORKDIR /app
COPY shared/ /app/shared/
COPY components/__init__.py /app/components/__init__.py
COPY components/trainer/ /app/components/trainer/
COPY legacy/DeclarativeProcessSimulation/GenerativeLSTM /tmp/legacy_src/GenerativeLSTM
RUN python /app/components/trainer/deploy/assemble_legacy.py --legacy /tmp/legacy_src --dest /opt/legacy \
    && rm -rf /tmp/legacy_src

RUN useradd --create-home --uid 10001 app \
    && mkdir -p /opt/legacy/GenerativeLSTM/output_files \
    && chown app:app /data/store /opt/legacy/GenerativeLSTM/output_files
USER app

EXPOSE 8000
CMD ["python", "-m", "components.trainer.adapter.service"]

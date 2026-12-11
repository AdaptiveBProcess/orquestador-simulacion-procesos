# Imagen del componente Predictor (paso 7). Contexto de construcción: la raíz del repo.
# Corre el código ORIGINAL de predicción (TensorFlow) en un proceso hijo del servicio.
# De legacy/ toma GenerativeLSTM (sin external_tools, input_files ni tests) y xes_writer.py (D12);
# assemble_legacy.py les aplica los parches P1' y P2 y falla si el código original cambió.
# Corre como root, como el resto de componentes (volumen compartido del almacén).
ARG PYTHON_VERSION=3.9
FROM python:${PYTHON_VERSION}-slim

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONPATH=/app \
    ORQ_STORE_PATH=/data/store \
    ORQ_HTTP_HOST=0.0.0.0 \
    ORQ_HTTP_PORT=8000 \
    ORQ_PREDICTOR_LEGACY=/opt/legacy \
    TF_CPP_MIN_LOG_LEVEL=3

COPY shared/deploy/requirements.txt /tmp/shared_requirements.txt
COPY shared/deploy/requirements-heavy.txt /tmp/requirements-heavy.txt
COPY shared/deploy/constraints.txt /tmp/constraints.txt

# git: el paquete externo `support_modules` (readers, utils, analyzers) se instala desde GitHub, fijado al commit
# de requirements.txt del repo original y SIN sus dependencias (arrastra pm4py, que sube NumPy a 2.x).
# build-essential: algunas dependencias de pm4py se compilan; se quita al terminar.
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
COPY components/predictor/ /app/components/predictor/
COPY legacy/DeclarativeProcessSimulation/GenerativeLSTM /tmp/legacy_src/GenerativeLSTM
COPY legacy/DeclarativeProcessSimulation/support_modules/xes_writer.py /tmp/legacy_src/support_modules/xes_writer.py
RUN python /app/components/predictor/deploy/assemble_legacy.py --legacy /tmp/legacy_src --dest /opt/legacy \
    && rm -rf /tmp/legacy_src

EXPOSE 8000
CMD ["python", "-m", "components.predictor.adapter.service"]

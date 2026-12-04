# Imagen del componente Declarative (paso 7). Contexto de construcción: la raíz del repo.
# Python puro y sin dependencias: la librería de reglas (shared/declarative_rules) no usa
# pandas ni networkx. No toma nada de legacy/ en tiempo de ejecución (D12).
# Corre como root, como el resto de componentes (volumen compartido del almacén).
ARG PYTHON_VERSION=3.11
FROM python:${PYTHON_VERSION}-slim

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONPATH=/app \
    ORQ_STORE_PATH=/data/store \
    ORQ_HTTP_HOST=0.0.0.0 \
    ORQ_HTTP_PORT=8000

RUN mkdir -p /data/store /app
WORKDIR /app
COPY shared/ /app/shared/
COPY components/__init__.py /app/components/__init__.py
COPY components/declarative/ /app/components/declarative/

EXPOSE 8000
CMD ["python", "-m", "components.declarative.adapter.service"]

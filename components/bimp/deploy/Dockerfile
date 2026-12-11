# Imagen del componente BIMP (paso 7). Contexto de construcción: la raíz del repo.
# La imagen ES la herramienta: parte de Java 8 (el motor de BIMP usa JAXB, que Java 9+
# ya no incluye; con Java 21 falla con NoClassDefFoundError) y ejecuta el motor como
# subproceso, sin Docker dentro de Docker (D11).
# De legacy/ solo se toma el .jar del motor (D12), no los ~310 MB de external_tools/.
# Se omite Xvfb y sus bibliotecas gráficas: el motor corre en modo sin pantalla
# (-Djava.awt.headless=true), comprobado con este mismo .jar.
# Corre como root, como Simod y Prosimos (volumen compartido del almacén).
FROM eclipse-temurin:8-jdk-jammy

RUN apt-get update \
    && apt-get install -y --no-install-recommends python3 python3-pip \
    && rm -rf /var/lib/apt/lists/*

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONPATH=/app \
    ORQ_STORE_PATH=/data/store \
    ORQ_HTTP_HOST=0.0.0.0 \
    ORQ_HTTP_PORT=8000

COPY shared/deploy/requirements.txt /tmp/shared_requirements.txt
COPY legacy/DeclarativeProcessSimulation/GenerativeLSTM/external_tools/bimp/qbp-simulator-engine.jar /opt/bimp/qbp-simulator-engine.jar

# Usamos uv (más rápido que pip) para la instalación de dependencias.
RUN pip install --no-cache-dir uv \
    && uv pip install --system --no-cache -r /tmp/shared_requirements.txt \
    && rm -rf /tmp/shared_requirements.txt

RUN mkdir -p /data/store /app
WORKDIR /app
COPY shared/ /app/shared/
COPY components/__init__.py /app/components/__init__.py
COPY components/bimp/ /app/components/bimp/

EXPOSE 8000
CMD ["python3", "-m", "components.bimp.adapter.service"]

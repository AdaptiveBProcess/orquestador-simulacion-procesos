# Agentes de aplicación

Este paquete contiene la lógica conversacional propia del orquestador:

- `supervisor.py`: coordina el diálogo, llama a herramientas y conecta los
  resultados con el flujo de trabajo.
- `providers/`: interfaz y adaptadores de proveedores LLM, junto con la carga
  de configuración de entorno.

Los clientes HTTP de los servicios de componentes no viven en este paquete.
Están separados en [`../clients/README.md`](../clients/README.md): adaptan el
contrato HTTP de cada servicio y pertenecen a la capa de integración del
orquestador, no a la lógica de los agentes de aplicación.

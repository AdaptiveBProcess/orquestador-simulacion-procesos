# Registro de decisiones

Formato: decisión, motivo y consecuencias. Fecha de la última revisión: 2026-12-10.

## Decididas

### D1. Las reglas declarativas son una librería compartida (opción A)
- **Decisión:** las reglas pasan a `shared/declarative_rules`, sin dependencias de TensorFlow. El predictor la usa en el mismo proceso. El componente Declarative es la cara conversacional: recibe y valida la regla y explica resultados.
- **Motivo:** en las variantes "Rules Based", cada paso de generación evalúa todas las actividades candidatas contra la regla. Por red sería inviable (opción C) y filtrar después de generar cambia el algoritmo (opción B).
- **Consecuencias:** se elimina la dependencia circular (el submódulo importaba `traces_evaluation` del repo padre). El criterio de parada de la generación viaja con esta lógica (ver D7).

### D2. La línea base es el commit actual del repo más dos parches
- **Referencia:** repo padre `DeclarativeProcessSimulation` en `1090059e09cfd4ff1f5d1c8e4d4e84cde45b821b` (22-oct-2026); submódulo `GenerativeLSTM` en `6cc041e8b6d64bd928134ec2b36b1993ae6666d2`.
- **Parches propios:** (P1') el número de procesos del `Pool` sale del parámetro `processes` de la tarea; sin esto el original usa todos los núcleos (ver D36); (P2) criterio de parada cuando la meta de la regla es 100 %.
- **Motivo:** sin P1 se agota la memoria en un equipo de 8 núcleos y 16 GB; sin P2 la generación con meta 100 % se detiene con 4 casos y Simod falla.
- **Consecuencias:** los parches los aplica la construcción del contenedor del componente (reemplazo de texto exacto en `components/predictor/deploy/assemble_legacy.py`); `docs/baseline/P1-P2.diff` queda como referencia histórica de la línea base (con P1 original, 4 procesos fijos).

### D3. Catálogo de artefactos con metadatos obligatorios
- **Decisión:** ver `shared/contracts/artifact-catalog.md`. Todo artefacto lleva `run_id`, escenario cuando aplica, log, marca de tiempo UTC, estado y, si corresponde, regla y variante.
- **Motivo:** hoy esa información está codificada en nombres de carpeta, y las corridas solo se distinguen por la hora (con zonas horarias mezcladas).

### D4. Contrato de tarea único
- **Decisión:** ver `shared/contracts/task-contract.md`. El éxito se verifica contra las salidas declaradas; las precondiciones se validan antes de ejecutar; los fallos son resultados.
- **Motivo:** BIMP devuelve código 0 sin producir salidas; Simod falla dentro de su ejecución con logs pequeños; `exit(1)` mata procesos.

### D5. Un único repositorio con regla de dependencias
- **Decisión:** estructura descrita en el `README.md` raíz. El chat y la orquestación viven en `orchestrator/` dentro del mismo repo.
- **Motivo:** más sencillo de operar y suficientemente escalable. Un proyecto nuevo se agrega con componentes nuevos y tipos de artefacto con su propio prefijo.

### D6. Los proyectos originales entran como un solo submódulo
- **Decisión:** solo `DeclarativeProcessSimulation` se agrega en `legacy/`. Su submódulo `GenerativeLSTM` llega anidado, fijado en `6cc041e`.
- **Motivo:** agregar `GenerativeLSTM` también en el nivel superior lo duplicaría.

### D7. Criterio de parada de la generación con meta 100 %
- **Decisión:** se conserva el comportamiento de P2 en la línea base.
- **Motivo:** en el original, al llegar la proporción a 1 la condición `current_prop < meta` deja de cumplirse, no se agregan más trazas y la parada exige haber llegado al tamaño del log. Con meta 100 % queda atascado.
- **Resuelto:** el criterio vive en el parche P2 de la imagen del Predictor (ver D36).

### D8. BIMP: rutas de BPMN y éxito falso
- **Decisión:** cuando BIMP se extrajo como componente (D28), el fallo original de la línea base quedó resuelto.
- **Fallo original:** el contenedor recibía una ruta de Windows (barras invertidas, relativa) y no encontraba el BPMN; aun así el código reportaba éxito, porque Java devolvía 0. Era un fallo conocido de la línea base (`docs/baseline/BASELINE.md`), registrado y no corregido en el código original.
- **Cómo se resolvió:** el componente BIMP localiza el BPMN él mismo (`_resolve`: un solo `*.bpmn` en la carpeta del modelo, o el que nombra el metadato `bpmn_file`), valida que sea XML y falla en precondiciones si no lo hay. El éxito se decide inspeccionando el CSV del resultado, nunca por el código de retorno (que el motor devuelve 0 incluso fallando).

### D9. Marcas de tiempo en UTC
- **Motivo:** los identificadores del original mezclan hora local (predictor) y UTC (Simod).

### D10. Cascarón de servicio compartido y composición en `infra/`
- **Decisión:** `shared/runtime` implementa lo que todo componente hace al recibir una tarea (validar, obtener artefactos, llamar al adaptador, verificar salidas, registrar, responder). `infra/` compone los despliegues por entorno.
- **Motivo:** sin esta pieza, cada componente reimplementaría el contrato, y nada levantaría los componentes juntos.
- **Consecuencias:** el transporte y el respaldo de datos (paso 6) quedan detrás del cascarón; el adaptador no los conoce.

### D11. La imagen del componente es la herramienta
- **Decisión:** no se usa Docker dentro de Docker. Simod y Prosimos parten de `nokal/simod` e invocan el programa directamente; BIMP parte de una imagen Java 8 con Xvfb y el jar.
- **Motivo:** el original lanza `docker run` desde el host con volúmenes montados; dentro de un contenedor eso exigiría Docker-in-Docker o montar el socket de Docker, ambos frágiles.
- **Consecuencias:** se resuelve al extraer cada componente, empezando por Simod (paso 7). Las rutas que ve cada herramienta las define el contrato.

### D12. Insumos y parches declarados por componente; `shared/` versionado
- **Decisión:** cada `deploy/` declara qué toma de `legacy/` y qué parches aplica; `shared/` se versiona y cada ficha indica la versión del contrato que usa (hoy: contrato v0, borrador del paso 4).
- **Motivo:** `legacy/` pesa mucho (`external_tools/`, unos 310 MB, de los que solo se usa un jar) y el código original asume rutas relativas al directorio de ejecución.
- **Consecuencias:** el contexto de construcción de cada imagen se limita a lo declarado. Los parches P1 y P2 solo entran en la imagen del predictor.

### D13. Transporte: HTTP con tareas asíncronas
- Decisión: cada componente expone un servicio HTTP: enviar tarea, consultar estado, ficha de capacidades y salud.
- Motivo: es lo más simple que cumple el contrato. shared/runtime lo oculta al adaptador, así que pasar a una cola más adelante no obliga a reescribir componentes.
- Runtime.shutdown acepta cancel_pending.

### D14. Respaldo de datos: disco local primero
- Decisión: shared/data_access guarda en local_store/ con la interfaz definitiva (guardar, obtener, listar, cambiar estado).
- Motivo: sirve para desarrollo y para validar el contrato; un respaldo accesible entre máquinas se agrega después sin cambiar la interfaz.

### D42. Respaldo S3/MinIO para entornos multi-máquina
- Decisión: se añade `S3ArtifactStore` (implementa `ArtifactStore` con boto3) y factoría `create_store(backend="local|s3")`. Compatible con AWS S3, MinIO, DigitalOcean Spaces, Wasabi y otros S3-compatibles.
- Motivo: el requisito original permite componentes en máquinas distintas (paso 6, E del handoff). El backend local (volumen compartido) no sirve entre máquinas. La interfaz `ArtifactStore` ya existía (D14); solo faltaba la implementación remota.
- Configuración: variables `ORQ_STORE_BACKEND` (local|s3), `ORQ_S3_BUCKET`, `ORQ_S3_ENDPOINT_URL`, `ORQ_S3_ACCESS_KEY`, `ORQ_S3_SECRET_KEY`, `ORQ_S3_REGION`, `ORQ_S3_PREFIX`. En `infra/local` se usa `local` por defecto; para MinIO se pasa `ORQ_STORE_BACKEND=s3` y las credenciales.
- Migración a otro proveedor: trivial — se escribe otra implementación de `ArtifactStore` (p.ej. `GCSArtifactStore`, `AzureBlobArtifactStore`) y la factoría la selecciona; ningún componente ni runtime cambia.

### D43. Gestor de paquetes: uv en lugar de pip
- Decisión: todos los Dockerfiles que instalan dependencias Python usan `uv pip install` (previa instalación de `uv` con `pip install uv`).
- Motivo: `uv` resuelve e instala dependencias en **segundos** frente a minutos de `pip`, con caché eficiente, descargas paralelas y mejor manejo de timeouts de red. Es drop-in replacement compatible con `requirements.txt`, `constraints.txt`, URLs git y flags `-c/--constraint`, `-r/--requirement`, `--no-deps`.
- Impacto: build de imágenes **mucho más rápido** (especialmente Predictor/Trainer con `support_modules` + pm4py + hyperopt). Reduce fallos transitorios de red (timeouts en PyPI).
- Requisito: Python 3.8+ (cumplido en todas las imágenes base).

### D15. Python mínimo de shared/: 3.9. 
shared/ no puede usar sintaxis ni librerías que exijan una versión más nueva. Debe tener pocas dependencias, porque se instalará dentro de entornos de TensorFlow ya fijados.

### D16. Identificadores: 
Formato, reglas e idempotencia en shared/contracts/identifiers.md

### D17. Metadatos de artefactos
Especificación v0 en shared/contracts/artifact-metadata.md; el esquema validable se deriva de ella.

### D18. Almacenamiento local
Disposición, escritura segura y materialización por copia en shared/data_access/README.md

### D19. Validación por registro de tipos
Las reglas de metadatos se validan en código a partir de shared/contracts/artifact-types.json; sin JSON Schema por ahora.

### D20. Motor del runtime 
Modelo de tareas, estados, verificación de salidas y reinicio en shared/runtime/README.md

### D21. Interfaz HTTP
Biblioteca estándar, cuatro rutas, errores en JSON y apagado ordenado; ver shared/runtime/HTTP.md

### D22. Componentes de ejemplo
Productor y consumidor en shared/runtime/examples/, fuera de components/, para validar el contrato; los modos de fallo reproducen casos de la línea base (BIMP, Simod, caída del proceso)

### D23. Composición local
Un contenedor por servicio, volumen con nombre para el almacén (no carpeta de Windows montada), usuario sin privilegios como objetivo (hoy solo lo cumplen los servicios de ejemplo; ver D38 y Abiertas), puertos solo en 127.0.0.1; ver infra/local/README.md

### D24. Simod como componente
- Dos tareas (AS-IS y TO-BE) porque cada entrada del runtime admite un solo tipo
- Simod se ejecuta como subproceso en una imagen derivada de nokal/simod
- El modelo se entrega aplanado desde best_result 
- El fallo conserva evidencia parcial
- `train_log_path` se reescribe para desacoplar la configuración del nombre del log

### D25. Prosimos como componente
- Una tarea (simular) sobre el TO-BE fusionado
- El éxito se verifica por los archivos de salida, el archivo de avisos es opcional y se limpia antes de cada ejecución.

### D26. Ejecución de programas externos en shared/runtime/process.py
- Lo usan Prosimos y BIMP. Simod conserva su propio ejecutor porque ya está verificado con el programa real.
- Migrarlo a process.py es opcional y se hará cuando se toque.

### D27. Merger como componente
- Lógica copiada de legacy/ con encabezado de origen
- Tercera entrada regla para la metainformación
- Tareas sin pareja registradas en attributes

### D28. BIMP como componente
- El éxito se decide por el contenido del CSV: el motor devuelve código 0 en todos sus fallos
- Tres correcciones al original comprobadas con el motor real (casos, nombres de distribución, errores propagados)
- Java 8 sin Xvfb

### D29. Declarative y la librería de reglas
- Reescrita en Python puro, idéntica al original (verificado) y 4-5 veces más rápida
- `validar_regla` produce el artefacto de reglas a partir del texto
- No cumplir la meta es un resultado, no un fallo
- Nuevo tipo declarative.rule_report

### D30. Predictor como componente
- Tarea `predictor.generar_log`. Entradas: `modelo` (`declarative.model_package`) y `regla` (`declarative.rules`). Salidas: `generado` (`declarative.generated_log`, con `<log>.csv` y `.xes`) y `diagnostico` (opcional, `declarative.prediction_diagnostics`).
- La predicción corre el código original en un proceso hijo, para que el servicio siga vivo si el sistema lo mata.
- Códigos de fallo: `timeout`, `killed` (reintentable), `predictor_failed`, `missing_output`, `invalid_output`, `empty_output`.
- El éxito se decide por el log generado (existe, se lee, tiene casos), no por el código de retorno.
- Precondiciones: variante válida, `procesos >= 1`, paquete de modelo completo, regla válida con actividades existentes en el modelo.
- `procesos` es parámetro explícito (defecto 4) y `timeout_segundos` tiene defecto 7200.
- No cumplir la meta es un resultado (como en D29), no un fallo.
- Riesgo abierto: si el sistema mata a un proceso del `Pool` y no al padre, el original puede quedarse esperando; solo `timeout_segundos` lo detiene. La protección real es bajar `procesos`.

### D31. Entorno de TensorFlow compartido por Predictor y Trainer
- Versiones fijadas: `tensorflow-cpu==2.20.0`, `numpy==1.26.4`, `ml_dtypes==0.5.1`, `pandas==2.2.3`, `setuptools<81`, `pm4py==2.7.8.4`; `constraints.txt` repite las cuatro bases para que ninguna dependencia las cambie.
- NumPy 1.x es obligatorio: con NumPy 2 el entrenamiento original escribe `scale_args` con `np.float64(...)`, que `ast.literal_eval` no entiende.
- `setuptools<81` porque `hyperopt` necesita `pkg_resources`.
- `support_modules` se instala desde GitHub fijado a `1d123266fb127069b752fad0bb79bd74c8fe3e7b` con `--no-deps`, para que no arrastre NumPy 2.
- Deuda: `requirements.txt` y `constraints.txt` están duplicados en los dos componentes; unificarlos en `shared/`.

### D32. Trainer como componente
- Tarea `trainer.entrenar`. Entrada `log` (`declarative.event_log`) y `embeddings` opcional (`declarative.embeddings`, caché del mismo `log_name`). Salidas: `modelo` (`declarative.model_package`), `embeddings` y `optimizacion` (`declarative.optimization_results`).
- El entrenamiento original no falla en voz alta: imprime el error y sigue. Por eso el éxito se decide por el contenido del paquete (un `.h5`, `model_parameters.json` con las cinco claves obligatorias, `test_log.csv`, un `*_ASIS.csv`, `OP_*.csv`, par `ac_*.emb`/`rl_*.emb` no vacío y del mismo log), no por el código de retorno.
- Solo `opt_method="bayesian"`; el modo SLURM no se usa. El entrenamiento corre en un proceso hijo dentro del contenedor del Trainer.
- Acepta el log con encabezados legacy (`Case ID`…) o normalizados (`caseid`…) y lo convierte al formato legacy.
- Sin parches sobre el código original: solo se ensambla `GenerativeLSTM`.
- Sin caché de embeddings, el log necesita al menos 1024 eventos (límite del entrenamiento original).

### D33. Paquete de modelo: disposición única entre Trainer y Predictor
- Disposición: `*.h5` único en la raíz; `parameters/model_parameters.json` con `index_ac`, `index_rl`, `max_trace_size`, `scale_args` y `model_type`; `parameters/test_log.csv`; un `parameters/<log_name>_ASIS.csv`.
- El Trainer renombra el ASIS al `log_name` del artefacto. El Predictor lee `<log_name>_ASIS.csv`, así que ese nombre tiene que coincidir.
- Deuda: `model_io` está duplicado entre Predictor y Trainer (nombres y excepciones distintos, mismas claves obligatorias); valorar moverlo a `shared/contracts/`.
- Completa D3 y D17.

### D34. Los componentes pesados ejecutan el código original en un proceso hijo
- Aplica a Predictor y Trainer, con `shared/runtime/process.py` (D26). El hijo corre en su propia sesión y se termina por grupo de procesos al vencer el tiempo.
- Si el proceso muere por una señal, el fallo es `killed` y reintentable.
- El avance se informa con `ctx.report` cada 30 s.

### D35. Compatibilidad con el Python de la imagen
- `deploy/`, `adapter/` y `tool/` de cada componente deben funcionar en el Python de su imagen (3.9 hoy). Completa D15, que solo cubre `shared/`.
- No se usan APIs de 3.10+ que `ast` no detecta (`Path.write_text(newline=)`, `zip(strict=)`, `itertools.pairwise`, `int.bit_count`, `X | None` evaluado en ejecución, `match`).
- Probar solo en un Python más nuevo no detecta este fallo.

### D36. Parches con reemplazo de texto exacto (corrige D2)
- P1 deja de fijar el `Pool` en 4. Pasa a P1': `cpu_count = parms.get('processes') or multiprocessing.cpu_count()` (2 apariciones en `event_log_predictor.py`).
- P2 se conserva tal cual (1 aparición). El criterio de parada con meta 100 % (D7) vive en este parche, dentro de la imagen del Predictor.
- `components/predictor/deploy/assemble_legacy.py` aplica reemplazo de texto exacto y hace fallar la construcción si el original cambia (conteos esperados: 2 y 1).
- `docs/baseline/P1-P2.diff` conserva P1 original y queda como referencia histórica de la línea base; lo que se aplica es el reemplazo de `assemble_legacy.py`.

### D37. Los artefactos de entrada se materializan por copia y no se modifican
- El código original escribe dentro de la carpeta del modelo (`traces_generated/`, `SE_*`, `tst_*`, `gen_*`). Por eso el Predictor trabaja siempre sobre la copia materializada (D18) y el artefacto guardado no se toca.
- Los diagnósticos se recogen de esa copia y se publican como artefacto aparte.

### D38. El Trainer corre como root hasta definir un usuario común
- **Decisión:** la imagen del Trainer corre como root, igual que Simod, Prosimos, Merger, BIMP, Declarative y Predictor. Solo los servicios de ejemplo usan UID 10001.
- **Motivo:** el almacén es un volumen con nombre compartido por todos los servicios. Un volumen creado por un contenedor root queda `root:root` (755) y un UID distinto no puede escribir en él; se midió el 2026-12-08 en `/data/store` con el Trainer como UID 10001. El `chown -R` por corrida que hacía `demo_full_pipeline.py` era un parche del script y no servía para otros clientes.
- **Consecuencias:** el script ya no ajusta permisos. Pasar a un usuario común (abierta "Permisos en las imágenes Docker") exigirá un paso de inicialización del volumen o recrearlo, porque un volumen con nombre conserva el propietario con el que se creó.

### D39. Terminación inmediata de procesos hijo al apagar el servicio
- **Decisión:** al recibir SIGTERM, el servicio pide el apagado (`request_shutdown`), termina de inmediato el proceso hijo en ejecución (SIGTERM al grupo, 3 s de espera; SIGKILL, 2 s) y la tarea queda `fallida` con `interrupted` (`retryable=True`), el mismo código que `_recover` asigna al reiniciar.
- **Motivo:** `run_process` lanza el hijo con `start_new_session=True`, así que el SIGTERM de Docker no lo alcanza; el servicio se quedaba esperando al hijo hasta agotar la gracia (121 s medidos con el Trainer).
- **Alcance:** componentes que usan `run_process`: BIMP, Prosimos, Predictor y Trainer. Simod queda pendiente de migrar a `shared/runtime/process.py` (frente B). Las tareas ligeras (sin `run_process`) no cambian.
- **Trainer:** en este caso no registra modelo `parcial`; solo aplica `parcial` a timeout, señal y error. El entrenamiento interrumpido se pierde (sin checkpoints); esto solo hace la pérdida rápida y explícita.
- La espera en timeout sigue siendo 10 s + 5 s; en apagado, 3 s + 2 s. La causa de los 3,7 s medidos con root sigue sin determinar; pendiente repetir la medición tras este cambio.

### D40. Validación de `timeformat` como precondición del Trainer (amplía D32)
- **Decisión:** las precondiciones del Trainer comprueban que los timestamps del log se leen con el `timeformat` solicitado, con la misma función que usa el original (`pandas.to_datetime(..., format=...)`, ignorando las filas `Start`/`End`), y no con `datetime.strptime`.
- **Motivo:** el entrenamiento original no falla en voz alta; con un formato erróneo fallaba tarde y en silencio. `strptime` se descartó porque pandas 2.2.3 acepta 9 dígitos en `%f` (nanosegundos) y `strptime` no, lo que produciría rechazos falsos.
- **Costo:** segunda lectura de las columnas de tiempo durante las precondiciones (la primera la hace `inspect_log`); pequeño frente a un entrenamiento.
- **Salvedad:** se valida con el pandas del proceso del adaptador; si `ORQ_TRAINER_PYTHON` apunta a otro intérprete, el pandas del hijo podría diferir (la imagen fija pandas 2.2.3).

### D41. El modelo `parcial` del Trainer, demostrado en ejecución
- **Decisión:** cuando el entrenamiento termina en `timeout` (o por señal o error de salida), el Trainer registra la evidencia disponible como artefacto `modelo` en estado `parcial`, y el Predictor lo rechaza con `input_not_ready` porque solo acepta artefactos `completo` (D32, D33). Es un registro de diagnóstico, no un modelo utilizable.
- **Evidencia (medida el 2026-12-10, equipo de 8 núcleos y 16 GB):** con `PurchasingExample`, la caché de embeddings de línea base y `max_eval=1`, una corrida completa tarda 271 s. Con `timeout_segundos=150` (55 % de la duración) la tarea quedó `fallida/timeout` y el artefacto `modelo` se registró como `parcial`, con `status_reason` que lista los archivos requeridos faltantes. El corte ocurrió en la preparación de datos: solo había el log convertido a HDF5 (`event_log.h5`, 4 MB, en la subcarpeta con UUID del original) y un `OP_*.csv` de 0 bytes; sin pesos ni `parameters/`. El Predictor rechazó la entrada con `input_not_ready` («la entrada modelo está en estado parcial») antes de ejecutar nada.
- **Detalle:** el patrón `*.h5` de los archivos requeridos solo mira la raíz del paquete; el `event_log.h5` del original vive en una subcarpeta, así que no lo hace pasar por completo, como se quería.
- Con la interrupción del apagado (D39) no se registra `parcial`; esto aplica a timeout, señal y error.

## Abiertas

| Tema | Se decide en |
|---|---|
| Transporte entre componentes (cola, HTTP u otro) | Paso 6 |
| Cómo se publica `shared/` como paquete versionado y cómo lo consume cada imagen | Paso 6 |
| Qué componentes necesitan realmente `external_tools/` (hoy solo se conoce el jar de BIMP) | Paso 7 |
| Qué hacer con `external_tools/` (unos 310 MB; solo se usa el jar de BIMP) | Paso 7 (BIMP) |
| Por qué la generación produjo 76 casos y no ~101 | Paso 7 (predictor); ver `docs/baseline/BASELINE.md` |
| Autenticación entre componentes | sin ella por ahora, porque todo corre en local; se decide cuando haya componentes en máquinas distintas |
| Tiempo de parada de los contenedores con tareas en ejecución | Medido el 2026-12-08 con el Trainer y una tarea en ejecución: con UID 10001 y gracia de 120 s, `docker compose stop trainer` tardó 121 s (se agotó la gracia); con root y la gracia por defecto (10 s), 3,7 s; sin tareas activas, 0,9 s. **Con D39 (2026-12-10) el comportamiento cambia**: al recibir SIGTERM el servicio termina el hijo de inmediato (3 s + 2 s), así que la parada ya no debería agotar la gracia. Pendiente repetir la medición con D39 aplicado y revisar los registros durante la parada; la causa de los 3,7 s con root sigue sin determinar. El entrenamiento en curso se pierde en ambos casos (ver fila siguiente). El Predictor conserva 120 s de gracia, sin medir |
| Simod | Simod como usuario sin privilegios |
| Permisos en las imágenes Docker | Usuario común (uid fijo) en todas las imágenes de componentes. Hoy todos corren como root (D38); solo los servicios de ejemplo usan UID 10001. Un volumen con nombre conserva el propietario de su creación, así que el cambio exigirá inicializar o recrear el volumen |
| Duplicación Predictor/Trainer | `model_io`, `requirements.txt` y `constraints.txt` están duplicados entre componentes; valorar moverlos a `shared/` (ver D31 y D33) |
| Pérdida del entrenamiento al detener el contenedor | Medido el 2026-12-08: al detener el contenedor a mitad de un entrenamiento, la tarea queda `fallida` con `interrupted` y sin salidas (D39: ahora la terminación del hijo es inmediata). El original no guarda checkpoints. Mitigación posible: checkpoints, o conservar evidencia parcial al interrumpir |
| Memoria del Trainer | El Predictor tiene `mem_limit`; el Trainer no. Decidir el valor tras medir un entrenamiento real (referencia: con `max_eval=1`, la corrida de D41 tardó 271 s; el timeout a mitad deja solo datos preparados, no pesos) |
| Parámetros BIMP | Equivalencia numérica de los parámetros de distribución Prosimos→BIMP, sin verifica |

# Respaldos del panel — Guía del propietario (LUMAT)

Esta guía explica cómo configurar la descarga cifrada de respaldos en **Configuración → Operación → Respaldos**, cómo descargar un respaldo y cómo recuperarlo localmente sin depender de LUMAT.

> **Importante:** la sección de respaldos es exclusiva del **propietario de la cuenta** designado por LUMAT. Un administrador común no puede ver ni descargar respaldos. Si necesitas acceso, solicita a LUMAT la provisión o transferencia de la propiedad.

## 1. Qué incluye y qué no incluye

La descarga cifrada contiene **únicamente la base de datos PostgreSQL** de LUMAT (dump `.sql.gz`).

- **Incluye:** datos de la base PostgreSQL (clientes, mensajes, conversaciones, agenda, configuración almacenada en la base, etc.).
- **No incluye:** archivos multimedia externos (imágenes, audios, documentos de WhatsApp), secretos de entorno (`.env`), configuración de infraestructura, contenedores, nginx, certificados ni una reconstrucción integral del servidor.
- **No promete recuperación integral:** que un archivo tenga gzip/checksum válido o que exista una prueba de restauración registrada no garantiza que todo el sistema se recupere completamente. La prueba semanal de LUMAT solo verifica la restauración de la base en una base temporal y cuenta filas de `customers` y `messages`.

LUMAT mantiene además un respaldo operativo interno diario (retención de 14 días, prueba de restauración semanal y monitoreo) que **no depende** de tu clave ni de tu passphrase. Si nunca configuras una clave o si pierdes tu clave privada, ese respaldo operativo continúa funcionando.

### Cuatro cosas distintas que no debes confundir

| Elemento | Qué es | Para qué sirve | Quién lo conoce / guarda |
|---|---|---|---|
| **Contraseña del panel** | Tu contraseña de inicio de sesión en el panel de LUMAT | Iniciar sesión en el panel | Tú y el sistema de cuentas del panel |
| **Passphrase de respaldos** | Clave independiente del gateway de respaldos, distinta de tu contraseña del panel | Desbloquear la sección de respaldos, registrar/reemplazar la clave pública y autorizar cada descarga | Tú; LUMAT la entrega por canal seguro y el gateway guarda solo un hash |
| **Clave privada (`lumat-backup-key.txt`)** | Archivo de clave privada `age` generado en tu navegador | **Descifrar** los archivos `.sql.gz.age` en tu equipo | Solo tú; LUMAT no la recibe ni la conserva |
| **Respaldo cifrado (`respaldo-….sql.gz.age`)** | Copia cifrada del dump PostgreSQL | Contiene los datos, pero **por sí solo no se puede leer** | Tú, si lo descargas; requiere tu clave privada para recuperarlo |

El panel lo indica explícitamente: **la contraseña del panel inicia sesión en el panel; la passphrase de respaldos es independiente y solo se usa para el servicio de respaldos**; **descargar el archivo `.sql.gz.age` no es suficiente para recuperarlo: también necesitas tu clave privada**; y **LUMAT no conserva la clave privada ni puede recuperarla**.

## 2. Antes de empezar

Necesitas:

1. Que LUMAT haya provisionado tu cuenta como propietaria de respaldos (`backup_owner`) y que tu cuenta esté activa.
2. La **passphrase de respaldos** (passphrase del gateway), distinta de tu contraseña del panel. LUMAT te la entrega por un canal seguro; no se guarda en el panel ni se muestra en pantalla.
3. Un navegador compatible con la generación segura de claves (`crypto.getRandomValues`) y un lugar seguro para guardar archivos. Si el navegador no ofrece generador seguro, el panel muestra un error y no genera la clave.

La passphrase de respaldos se solicita para desbloquear la sección, para registrar o reemplazar la clave pública y **nuevamente para cada descarga**. La sesión del gateway dura 15 minutos. Tras 5 intentos fallidos, el acceso queda bloqueado temporalmente por 15 minutos.

### Autorización del propietario y sesión del panel

El servicio de respaldos exige **dos autorizaciones a la vez**:

- una sesión válida del gateway abierta con tu passphrase de respaldos, y
- una sesión activa del panel que corresponda al propietario actual de respaldos (`backup_owner` activo, cuenta activa y no bloqueada).

Por eso, si cierras sesión en el panel, revocas tus sesiones, cambias tu contraseña (lo que revoca tus otras sesiones del panel), tu sesión del panel expira, tu cuenta se desactiva o bloquea, o LUMAT transfiere la propiedad de respaldos a otra cuenta, **el acceso a nuevas descargas y autorizaciones se deniega inmediatamente**. Si había una autorización de descarga pendiente, queda revocada. Un archivo ya descargado sigue siendo tuyo y solo depende de tu clave privada; una descarga que ya estaba en curso no puede "retirarse" de los bytes ya entregados. Si el servicio del panel no está disponible para verificar tu autorización, el gateway falla de forma cerrada (no entrega estado ni descargas) hasta que vuelva a estarlo.

## 3. Configurar tu clave pública

1. Entra al panel y abre **Configuración → Operación → Respaldos**.
2. Ingresa tu **Passphrase de respaldos** y pulsa **Desbloquear**.
3. En la tarjeta **Seguridad de descargas**, pulsa **Configurar clave pública** (o **Reemplazar clave pública** si ya tienes una).
4. Pulsa **Generar par de claves**. El par de claves `age` (X25519) se genera **exclusivamente en tu navegador** usando `crypto.getRandomValues`.
5. Pulsa **Descargar clave privada**. El archivo se llamará `lumat-backup-key.txt`. Debes completar esta descarga antes de poder confirmar la custodia: la casilla de confirmación permanece deshabilitada hasta que el panel registra que iniciaste la descarga de la clave privada.
6. Lee y confirma la casilla de custodia: confirmas que descargaste y guardaste la clave privada en un lugar seguro y entiendes que LUMAT no la conserva ni puede recuperarla y que sin ella no podrás descifrar los respaldos descargados.
7. Ingresa nuevamente la **Passphrase de respaldos** y pulsa **Registrar clave pública**.

Qué ocurre en el servidor:

- Solo se envía y registra la **clave pública** `age1…` junto con su **fingerprint** (SHA-256) y la fecha de registro.
- La **clave privada nunca se envía a LUMAT** ni se guarda en la base de datos, el servidor, variables de entorno, registros, auditoría, almacenamiento del navegador o archivos temporales. Solamente existe en tu navegador y en el archivo `lumat-backup-key.txt` que descargaste.
- El panel muestra la clave pública, el fingerprint, la fecha de registro y la versión de la clave.

### Custodia de `lumat-backup-key.txt`

- Guarda `lumat-backup-key.txt` en un lugar seguro (por ejemplo, un gestor de secretos o un dispositivo cifrado de confianza).
- **Conserva una segunda copia segura en un lugar separado** (otro dispositivo, medio cifrado o caja de seguridad). Si pierdes una copia, la otra te permite recuperar tus respaldos.
- No envíes la clave privada por correo, mensajería, chat ni la subas a servicios en la nube no confiables.
- No la guardes dentro del servidor de LUMAT ni en el repositorio del proyecto.
- El archivo `lumat-backup-key.txt` incluye instrucciones de recuperación como comentarios; ábrelo con un editor de texto para leerlas.
- LUMAT no conserva la clave privada y **no puede recuperarla** por ti.

## 4. Rotación de clave

Si necesitas cambiar tu clave (por ejemplo, porque generaste una nueva o sospechas que la anterior se expuso):

1. Abre de nuevo el asistente con **Reemplazar clave pública**.
2. Genera un par nuevo en el navegador, descarga el nuevo `lumat-backup-key.txt` (paso obligatorio antes de confirmar custodia) y confirma la custodia.
3. Ingresa la passphrase de respaldos y registra la nueva clave pública.

Al rotar la clave:

- Se invalida cualquier **autorización de descarga pendiente**.
- La nueva clave **no recupera descargas antiguas**: los archivos `.age` anteriores siguen necesitando la clave privada con la que fueron cifrados. Conserva la clave privada anterior mientras necesites descifrar descargas viejas.
- **Puedes generar descargas nuevas** de los respaldos que aún estén disponibles: cada descarga futura se cifra con la clave pública vigente; no es necesario "recifrar" los respaldos almacenados.
- LUMAT te recomienda mantener una segunda copia segura separada de la clave privada vigente.

## 5. Descargar un respaldo cifrado

1. En **Respaldos**, revisa el **Historial de respaldos** (orden descendente por fecha). Solo los respaldos completos y disponibles tienen el botón **Descargar cifrado** habilitado; si no está disponible verás el motivo (por ejemplo, archivo expirado/no disponible, sin clave configurada o archivo incompleto).
2. Pulsa **Descargar cifrado** sobre el respaldo deseado.
3. Aparece el diálogo **Descargar respaldo cifrado** con un **aviso de archivo sensible**: el respaldo contiene datos sensibles del sistema, está cifrado y **descargarlo no es suficiente para recuperarlo: también necesitas tu clave privada (`lumat-backup-key.txt`)**. Guarda el archivo en un lugar seguro y no lo compartas. Marca la casilla de confirmación.
4. Ingresa nuevamente la **Passphrase de respaldos** y pulsa **Autorizar y descargar**.
5. El navegador inicia la descarga same-origin del archivo `<fecha>.sql.gz.age`. La transferencia se hace en streaming directo al disco del navegador; el panel no carga el respaldo completo en memoria ni muestra un porcentaje de progreso falso.
6. El panel avisa que la descarga fue iniciada y que **no puede confirmar que el archivo se guardó** en tu dispositivo: verifica tú mismo que el archivo terminó de descargarse. Necesitarás tu clave privada `lumat-backup-key.txt` para recuperarlo.

Reglas y límites de descarga:

- Cada descarga requiere una **autorización de un solo uso** que vence a los 60 segundos y está vinculada a tu usuario, tu sesión del gateway, tu sesión del panel, el respaldo y la versión/fingerprint de la clave pública.
- Solo puedes tener **una descarga en curso a la vez** por usuario.
- Máximo **5 autorizaciones/descargas por hora** por usuario.
- Estos límites se mantienen aunque el servicio de respaldos se reinicie o tenga varios procesos (se guardan en el estado propio del gateway, sin Redis); el bloqueo de descarga concurrente se libera automáticamente si el proceso se cae o la conexión se corta.
- Si la autorización vence, la descarga se cancela/interrumpe, cambias la clave pública, pierdes la autorización del panel (logout, revocación, transferencia, etc.) o la passphrase se restablece, debes volver a autorizar.
- El archivo descargado es `.sql.gz.age` (dump PostgreSQL comprimido con gzip y cifrado con `age`); nunca se entrega el dump sin cifrar.

## 6. Recuperación local sin depender de LUMAT

El archivo `.sql.gz.age` se descifra con la herramienta estándar [`age`](https://github.com/FiloSottile/age) y tu archivo `lumat-backup-key.txt`. La recuperación cubre **solo PostgreSQL**; no reconstruye multimedia ni infraestructura.

### Tres niveles distintos de recuperación

- **Recuperar el archivo (descifrar):** convertir `respaldo.sql.gz.age` en `respaldo.sql.gz` usando `age` y `lumat-backup-key.txt`. Sin la clave privada correcta, el archivo cifrado no se puede leer.
- **Restaurar la base de datos:** descomprimir el `.sql.gz` y cargar el SQL en un servidor PostgreSQL. Esto restaura las tablas y datos incluidos en el dump; debes verificar el entorno antes de hacerlo sobre una base productiva.
- **Recuperación integral de la aplicación:** reconstruir todo LUMAT (base PostgreSQL + archivos multimedia de `lumat_media` + secretos de entorno + nginx/compose + integraciones externas + validación funcional). F2 **no** incluye ni demuestra esto.

Requisitos en un equipo de confianza:

- `age` instalado (implementación oficial compatible con el formato age).
- `gzip` y `psql` (cliente PostgreSQL) para descomprimir y restaurar.
- Un servidor PostgreSQL de destino (idealmente una instancia de prueba/restauración, no directamente producción sin plan de cambio).

Pasos:

```bash
# 1. Descifrar el respaldo con tu clave privada
age -d -i lumat-backup-key.txt respaldo.sql.gz.age > respaldo.sql.gz

# 2. Verificar que el gzip es válido y descomprimirlo
gzip -t respaldo.sql.gz
gzip -dc respaldo.sql.gz > respaldo.sql

# 3. Restaurar el SQL en la base PostgreSQL de destino
#    (ajusta el usuario, host y nombre de la base; por ejemplo, una base temporal)
psql "$DATABASE_URL" -v ON_ERROR_STOP=1 -f respaldo.sql
```

Notas prácticas:

- Si `age -d` falla, revisa que estés usando el archivo `lumat-backup-key.txt` correcto (la clave que corresponde a la fecha del respaldo) y que el archivo no se haya modificado o truncado.
- `age` verifica la integridad criptográfica del contenido al descifrar; aun así, valida el entorno antes de restaurar sobre una base productiva.
- **Si no usas terminal**, la recuperación requiere un equipo/herramienta de confianza que implemente el formato `age` (herramientas gráficas o utilidades compatibles con `age`). LUMAT **no incluye actualmente una herramienta gráfica propia** de recuperación; un “GUI de recuperación externa” es una iniciativa independiente, no disponible como parte de F2. Si no tienes capacidad técnica, pide apoyo a tu equipo de TI o a un proveedor de confianza: no subas la clave privada ni el respaldo cifrado a servicios web desconocidos. LUMAT no realiza la recuperación local por ti ni se compromete a hacerlo.
- Mantén juntos el respaldo `.age` y la clave privada correcta; sin la clave privada no hay forma de descifrarlo.

## 7. ¿Qué pasa si pierdo la clave privada, la passphrase o cambia la propiedad?

### Si pierdes la clave privada (`lumat-backup-key.txt`)

- **No podrás descifrar las descargas `.age` antiguas** cifradas con esa clave. LUMAT no conserva la clave privada ni puede recuperarla.
- Una **clave nueva no recupera descargas antiguas**.
- Si todavía hay respaldos operativos disponibles (dentro de la retención de 14 días), puedes generar una clave nueva, registrarla y descargar **nuevas copias cifradas** de esos respaldos.
- Revisa si tienes tu segunda copia segura; si aparece más tarde, úsala para descifrar los archivos antiguos.

### Si pierdes la passphrase de respaldos

- La passphrase de respaldos solo protege el acceso a la sección de respaldos y las autorizaciones; **no es tu clave privada** y no afecta la capacidad de descifrar archivos que ya descargaste.
- LUMAT puede restablecer la passphrase mediante el procedimiento administrativo en el servidor (`recover-passphrase`), sin cambiar tu clave pública ni tus respaldos. Al restablecerla se invalidan las sesiones y autorizaciones pendientes del gateway (debes volver a desbloquear/descargar). Solicítalo por el canal acordado.

### Si cambia la propiedad de respaldos (transferencia)

- La transferencia se coordina en dos pasos: primero el panel cambia la cuenta propietaria y luego el gateway rota la passphrase al nuevo propietario. Durante ese intervalo el acceso a respaldos falla de forma cerrada (ninguna de las dos cuentas puede descargar).
- Al completarse, la cuenta anterior pierde el acceso, se borra la clave pública registrada en el gateway y la nueva cuenta propietaria debe generar y registrar **su propia** clave con **su propia** passphrase.
- La cuenta anterior conserva los archivos que ya había descargado y puede descifrarlos con su antigua clave privada; no recibirá nuevas copias cifradas.

### Si pierdes una copia de la clave privada

- Usa tu segunda copia segura. Por eso se recomienda conservar dos copias separadas.

## 8. Estados que verás en la sección

La sección distingue deliberadamente estados reales y no muestra “salud” sin evidencia:

- **Operativo:** hay un último respaldo exitoso registrado y actualizado.
- **Respaldo atrasado:** el último respaldo exitoso supera la antigüedad esperada.
- **Fallo de generación:** el último intento de generación falló; revisa el monitoreo operativo de LUMAT.
- **Sistema no configurado:** aún no hay configuración/manifiesto completo de respaldos.
- **Información no disponible / información parcial:** el gateway o el manifiesto no pudieron entregar el estado completo; no asumas que el respaldo está actualizado.
- **Acceso restringido:** tu cuenta no tiene la propiedad de respaldos, tu sesión del panel no es válida para el propietario actual, o no hay sesión/passphrase válida del gateway.
- **Clave no configurada:** falta registrar tu clave pública; las descargas están deshabilitadas.
- **Respaldo histórico (gzip verificado):** archivo existente sin manifiesto o sin verificación completa; se informa como histórico y no se presenta como restauración verificada.
- **Última prueba de restauración:** solo se muestra si existe un drill registrado, con el archivo probado y su alcance explícito (no implica recuperación integral).

## 9. Resumen de responsabilidades

- **LUMAT:** mantiene el respaldo operativo diario, la retención, la prueba semanal de restauración y el monitoreo; provee el gateway y la passphrase de respaldos; puede restablecer la passphrase del gateway; no conserva la clave privada ni puede recuperarla; no puede confirmar que un archivo se guardó en tu dispositivo.
- **Propietario:** custodia la clave privada `lumat-backup-key.txt` y su segunda copia; elige y mantiene reservada una passphrase de respaldos segura (distinta de la contraseña del panel); guarda los archivos `.sql.gz.age` en un lugar seguro; realiza o coordina la recuperación local.
- **Ninguna de las partes puede recuperar** la clave privada si se pierde: no existe promesa de recuperación por parte de LUMAT.

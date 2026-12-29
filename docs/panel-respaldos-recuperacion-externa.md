# Propuesta conceptual — GUI de recuperación externa de respaldos (S20)

> **Estado:** propuesta conceptual únicamente. **No implementada**, sin código, sin prototipo y
> sin compromiso de entrega. Se documenta separada del panel porque el owner pidió evaluarla
> como iniciativa independiente (S20; `docs/panel-respaldos-arquitectura.md` §7 punto 5 y
> `docs/panel-respaldos-propietario.md` §6).

## 1. Problema y usuario objetivo

Hoy la recuperación local de un respaldo cifrado requiere una terminal:

```bash
age -d -i lumat-backup-key.txt respaldo.sql.gz.age > respaldo.sql.gz
gzip -dc respaldo.sql.gz > respaldo.sql
psql "$DATABASE_URL" -f respaldo.sql
```

El usuario objetivo de esta propuesta es un **propietario no técnico** que tiene en su poder:

1. un archivo **`.sql.gz.age`** descargado desde el panel (cifrado con su clave pública `age`), y
2. su archivo **`lumat-backup-key.txt`** (clave privada `AGE-SECRET-KEY-1…` + instrucciones como
   comentarios, generada en su navegador).

Lo que necesita es una herramienta visual, **local y sin conexión**, para verificar que el par
archivo+clave es válido, descifrar el respaldo y obtener instrucciones claras para restaurar la
base PostgreSQL — sin que su clave privada ni su respaldo salgan nunca de su equipo.

## 2. Principio de diseño y modelo de confianza

- **Cero red por diseño.** La herramienta no abre conexiones salientes ni escucha puertos; no
  envía la clave privada, el archivo cifrado ni el resultado a ningún servicio (ni a LUMAT, ni a
  telemetría, ni a un servidor de actualización).
- **La clave privada nunca se transmite ni se persiste fuera de su archivo original.** La GUI la
  lee del `lumat-backup-key.txt` que el usuario elige, la usa solo en memoria/proceso local y no
  la copia a temporales, logs, portapapeles ni almacenes del sistema operativo.
- **Descifrado con una implementación `age` compatible y establecida.** La propuesta es ejecutar
  un binario/implementación `age`-compatible **dentro de la propia herramienta local** (por
  ejemplo, un binario oficial `FiloSottile/age` firmado y empaquetado, invocado como subproceso
  local), en lugar de reimplementar `age` en la GUI. Así el `.sql.gz.age` sigue siendo recuperable
  con la herramienta estándar (`age -d -i …`) aunque la GUI desaparezca.
- **La GUI no es una copia de seguridad.** El respaldo operativo interno de LUMAT (14 días,
  `pg_dump | gzip`), su prueba semanal y el monitoreo siguen siendo responsabilidad de LUMAT y no
  dependen de esta herramienta ni de la clave del cliente.
- **Distribución verificable.** Binarios firmados, checksums publicados y código reproducible;
  verificación de firma/checksum visible antes de la primera ejecución (ver §6).
- **El resultado de la verificación no promete más de lo que prueba.** Un descifrado correcto y
  `gzip -t` válido demuestran integridad del archivo, no una restauración integral del sistema;
  la restauración de PostgreSQL es un paso separado que depende del entorno del cliente (ver
  `docs/panel-respaldos-propietario.md` §1).

## 3. Flujos de artefactos

```
lumat-backup-key.txt  ──┐
                        ├─►  GUI local (sin red)  ──►  respaldo.sql.gz  ──►  respaldo.sql
respaldo-….sql.gz.age ──┘        │                        (descifrado)        (descomprimido)
                                 ├─► verificación gzip -t + tamaño + SHA-256 local
                                 └─► instrucciones de restauración (documento visible/copiable)
```

1. El usuario descarga desde el panel el `.sql.gz.age` (flujo ya existente: S3/S7/S8).
2. El usuario ya posee `lumat-backup-key.txt` (generado en el navegador; el panel insiste en una
   segunda copia segura separada).
3. Con la GUI local, el usuario abre ambos archivos **en su propio equipo**, obtiene
   `respaldo.sql.gz` (y opcionalmente `respaldo.sql`) y sigue las instrucciones de restauración.
4. Nada de este flujo necesita la aplicación LUMAT, el gateway de respaldos ni secretos internos
   de LUMAT (consistente con `docs/panel-respaldos-arquitectura.md` §5, S18).

## 4. Pasos de UX propuestos (sin implementación)

1. **Bienvenida y modelo de confianza.** Pantalla inicial en español claro: qué hace la
   herramienta, que funciona sin internet, que la clave privada no se envía a ningún lado, y la
   distinción entre `lumat-backup-key.txt` (clave privada, solo del cliente) y
   `respaldo-….sql.gz.age` (respaldo cifrado; por sí solo no se puede leer).
2. **Abrir archivos.** Dos selectores de archivo (o arrastrar y soltar): primero el archivo
   cifrado `.sql.gz.age`, luego `lumat-backup-key.txt`. La herramienta reconoce el tipo por
   extensión/contenido (cabecera `age-encryption.org/v1`, prefijo `AGE-SECRET-KEY-1`) y explica
   si el usuario eligió los archivos al revés.
3. **Verificación previa.** Mostrar nombre del archivo cifrado, tamaño, SHA-256 calculado
   localmente y confirmación de que la clave privada tiene formato `age` válido (sin mostrar su
   contenido). Si el respaldo tiene manifiesto/checksum de referencia, permitir compararlo.
4. **Descifrar y descomprimir.** Botón “Descifrar respaldo”. Indicador de progreso real basado en
   bytes leídos (o barra indeterminada honesta si no se puede medir), sin prometer velocidad ni
   progreso falso. Al terminar: confirmación de `gzip -t` válido, tamaño, SHA-256 del `.sql.gz`
   resultante y opción de guardar también el `.sql` descomprimido.
5. **Instrucciones de restauración.** Pantalla final con:
   - explicación de que el archivo descifrado **contiene datos sensibles** y debe guardarse con
     cuidado (o eliminarse si ya no se necesita);
   - pasos de restauración en PostgreSQL en un equipo de confianza, con los comandos visibles
     (`psql … -f respaldo.sql` / `gzip -dc … > respaldo.sql`), un botón de copiar texto y una
     advertencia de que la restauración **no** reconstruye archivos multimedia externos,
     secretos de entorno ni la infraestructura completa;
   - recordatorio de que LUMAT no puede recuperar la clave privada ni descifrar el archivo por el
     cliente.
6. **Cierre.** Botón “Limpiar” que olvida rutas y contenido de la sesión, y advertencia de que la
   herramienta no borra los archivos que el usuario guardó.

## 5. Estados de error esperados

| Estado | Qué lo dispara | Mensaje y acción sugerida |
|---|---|---|
| **Clave incorrecta** | La clave privada abre el archivo pero la comprobación final falla (firma/igualdad) o `age` reporta error de descifrado | “Esta clave privada no corresponde a este respaldo.” No modificar el archivo; ofrecer probar otra copia de la clave; recordar que una clave nueva no descifra respaldos antiguos |
| **Cifrado truncado o alterado** | Cabecera `age` incompleta, tamaño menor al esperado, error de autenticación `age` | “El archivo cifrado está incompleto o dañado.” Sugerir re-descargar desde el panel si el respaldo aún está disponible; no intentar reparar |
| **Archivo no es un respaldo LUMAT** | Extensión/contenido que no corresponde (`.sql.gz.age` ausente o no `age`) | Explicar qué tipo de archivo se espera; no intentar descifrar |
| **Clave perdida o ilegible** | El usuario no tiene `lumat-backup-key.txt` o el archivo está dañado | Explicar que LUMAT no conserva la clave privada y no puede recuperarla; indicar cómo generar una clave nueva y descargar de nuevo los respaldos operativos aún disponibles |
| **Gzip inválido tras descifrar** | `age` descifra pero `gzip -t` falla | No ofrecer restauración; reportar archivo corrupto y sugerir nueva descarga |
| **Sin espacio en disco** | El guardado del `.sql.gz`/`.sql` falla | Cancelar limpiamente, indicar espacio requerido, ofrecer borrar temporales de la propia herramienta |
| **Error del binario `age` empaquetado** | Falta el binario, falla de ejecución, plataforma no soportada | Explicar cómo verificarlo/reinstalar y ofrecer los comandos equivalentes de `age` oficial |
| **Permiso denegado al escribir** | El usuario elige una carpeta sin permiso | Pedir otra carpeta; no ejecutar como administrador |

Cada estado debe dejar intactos los archivos del usuario y no filtrar la clave privada en
mensajes, logs ni diálogos de error.

## 6. Consideraciones de seguridad

- **Sin subida, sin telemetría, sin red.** Idealmente compilada o empaquetada para operar sin
  red; si la herramienta se distribuye con actualizaciones, la comprobación es explícita,
  verificable y desactivable, y nunca envía datos del usuario.
- **Sin secretos en logs/temporales.** No escribir la clave privada ni contenido descifrado en
  logs, archivos temporales, historial de recientes del sistema, portapapeles automático ni
  almacén de credenciales; limpiar buffers en lo posible y documentar las limitaciones del SO.
- **Protección del resultado descifrado.** El `.sql.gz`/`.sql` resultante son datos personales en
  claro: advertir antes de guardarlo, no crear copias en ubicaciones sincronizadas, ofrecer
  borrado seguro de los temporales propios.
- **Firma y cadena de suministro.** Binarios/release firmados, checksums publicados, build
  reproducible, dependencia de `age` oficial con versión y checksum fijados (mismo criterio que
  `scripts/verify_f2_recovery.py`, que verifica el binario oficial `age v1.4.0`). Sin
  auto-actualización silenciosa.
- **Validación de entrada estricta.** Tamaños máximos, rutas normalizadas, sin seguir symlinks,
  sin permisos elevados, sin ejecución de contenido incrustado.
- **Compatibilidad de plataformas.** Definir explícitamente el sistema operativo objetivo
  (p. ej. Windows/macOS/Linux de escritorio) y el formato de empaquetado; fuera de esa lista,
  documentar los comandos `age` manuales. La propuesta no promete iOS/Android ni un servicio web.
- **Cadena de custodia.** La herramienta no almacena, indexa ni recuerda resúmenes de claves o
  respaldos; no implementa cuentas, contraseñas propias ni licencias con conexión.

## 7. No objetivos explícitos (fuera de alcance)

- No es una copia de seguridad remota, un servicio en la nube ni un portal de recuperación.
- No sustituye el respaldo operativo interno de LUMAT ni su monitoreo/prueba de restauración.
- No implementa restauración automática en el servidor de LUMAT ni acceso al VPS.
- No recupera archivos multimedia externos, secretos de entorno (`.env`), contenedores, nginx ni
  la infraestructura completa.
- No cambia el formato de cifrado ni vuelve a cifrar respaldos antiguos; sigue siendo
  interoperable con `age` oficial.
- No promete recuperación si se perdió la clave privada.
- No es una herramienta de administración de claves (no genera ni rota claves por el usuario;
  eso ocurre en el panel).
- No incluye todavía una decisión de producto sobre soporte, distribución o mantenimiento.

## 8. Decisiones de producto pendientes del owner

1. **¿Se quiere financiar y mantener esta herramienta?** Si no, la guía del propietario y los
   comandos `age` manuales siguen siendo el camino oficial.
2. **Alcance de plataformas** (SO de escritorio soportados y arquitectura) y forma de
   distribución (instalador firmado, aplicación de escritorio, ejecutable portable).
3. **Cómo se empaqueta/invoca `age`**: binario oficial embebido por plataforma, subproceso desde
   una instalación local existente, o ambos, con su política de actualización y checksum.
4. **Nivel de automatización de la restauración**: solo generar archivos + instrucciones, o
   ofrecer un asistente que ejecute `psql` contra una base local que el usuario indique (con las
   implicaciones de seguridad y soporte que conlleva).
5. **Marca y textos legales**: nombre del producto, avisos de datos sensibles, licencia de
   código abierto o binario propietario, y si se publica el código fuente.
6. **Idioma(s)** y accesibilidad objetivo (p. ej. español primero, ¿multi-idioma?).
7. **Criterios de aceptación**: pruebas con vectores `age` sintéticos, verificación de que la
   herramienta no abre red (prueba sin red), revisión de seguridad independiente antes de
   distribuir.
8. **Relación con el panel**: ¿la GUI se enlaza desde la sección Respaldos cuando exista, o se
   entrega como descarga independiente de LUMAT?

Hasta que estas decisiones se resuelvan, esta propuesta no cambia el estado de F2: la sección
Respaldos documenta la recuperación con `age` y la guía del propietario
(`docs/panel-respaldos-propietario.md`) sigue siendo la referencia operativa.

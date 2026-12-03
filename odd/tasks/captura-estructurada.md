# captura-estructurada — U3 (F03 + F06)

Feature: renderizar los datos capturados de la conversación como filas etiqueta/valor en las tarjetas de resumen, y quitar la procedencia inventada de la memoria del cliente.
Base: `main` en `87404ba2a` (cierre del PR #921).
Fuente del traspaso: `odd/tasks/panel-fixes-inmediatos-source.md` (F03, F06).
Alcance autorizado: F03 (exposición aditiva + renderer compartido) y F06 (etiqueta de procedencia). Nada de F04, F05, F07–F14.

## Specs

S1. «Exposición aditiva de los campos capturados de la conversación correspondiente y renderer compartido con respaldo al texto original.»

S2. «Omitir campos ausentes; si no hay datos utilizables, conservar el texto.»

S3. «No sustituirlos por datos actuales de Customer, no modificar históricos ni usar otro llamado al modelo para dar formato.»

S4. «Mantener los demás bloques del resumen.»

S5. «Usar una lista explícita de campos permitidos en ambos endpoints.»

S6. «Normalizar los alias conocidos —por ejemplo, address/direccion— y definir cuál prevalece si aparecen ambos, evitando filas duplicadas.»

S7. «No exponer ni renderizar automáticamente claves desconocidas.»

S8. «Conservar el texto original como respaldo sin modificar los datos almacenados.»

S9. «Agregar pruebas de filtrado y normalización.»

S10. «F06 puede resolverse independientemente.» — y, sobre la memoria: «Sigue siendo una procedencia injustificada para ese memo. Corresponde quitar esa etiqueta.»

S11. «Incluir pruebas de ambas rutas y validación visual desktop/mobile.»

S12. (reemplaza la decisión anterior; ver L7) Cuando el mapa capturado tiene campos válidos y el resumen es vacío o no incluye el bloque «Datos capturados», igual deben verse esos campos, sin perder la prosa original: si hay otros bloques, el bloque de captura se inserta después de «Motivo» (o primero si no hay motivo); si la prosa no parsea, se muestra la prosa original y las filas debajo; si el resumen es vacío, solo las filas, sin párrafo vacío.

## Contrato de campos (único, aplicado en backend y frontend)

Orden de las filas = orden de esta tabla. La etiqueta es la que se muestra; la clave canónica es la que sale del backend.

| Fila | Clave canónica | Alias aceptados, en orden de precedencia |
| --- | --- | --- |
| Nombre | `name` | `nombre` |
| Correo | `email` | `correo` |
| Teléfono | `phone` | `telefono`, `phone_e164` |
| Comuna | `comuna` | — |
| Dirección | `address` | `direccion` |
| Equipo | `equipment` | `tipo_equipo` |
| Problema | `failure` | — |

Reglas de normalización:

1. Solo esas claves pueden salir del backend y solo esas filas pueden renderizarse. Cualquier otra clave se descarta antes de salir del servidor y el frontend no la renderiza aunque la reciba.
2. Para una fila, prevalece la primera clave de la lista que tenga un valor escalar no vacío. Si la canónica está vacía y el alias tiene valor, gana el alias. La fila se emite una sola vez.
3. Valores: texto recortado; números y booleanos convertidos a texto; objetos, listas, `null` y cadena vacía cuentan como ausente.
4. Si no sobrevive ninguna fila, el backend no emite el mapa (`null`) y el frontend conserva el texto original del bloque.
5. Los datos almacenados no se reescriben: el filtrado y la normalización ocurren al serializar.

Superficies donde se aplica: `app/services/captured_fields.py` (nuevo, backend) y `web/src/components/shared/capturedFields.ts` (nuevo, frontend). Ambas tablas se mantienen en paralelo y se fijan con pruebas propias.

## Tasks

| ID | Tarea | Specs | Ruta | Commit |
| --- | --- | --- | --- | --- |
| T1 | Módulo backend de allowlist, normalización y alias; pruebas de filtrado, precedencia y vacío | S5–S9 | writer | `feat(api): …` |
| T2 | Exposición aditiva: `conversation_captured` en el detalle de visita y `captured` en el caso de la ficha, desde `Conversation.captured_data` de su `conversation_id`; `null` cuando no hay conversación o no queda fila | S1–S3, S8 | writer | (mismo commit que T1) |
| T3 | Actualizar las tres aserciones de conjunto exacto de claves y cubrir las dos rutas | S9 | writer | (mismo commit que T1) |
| T4 | Módulo frontend espejo + renderer compartido en `ConversationSummary` con prop `captured` opcional y respaldo al texto; otros bloques intactos | S1, S2, S4–S7, S8 | writer | `feat(panel): …` |
| T5 | Integración en `AppointmentDetail` y `ClientFicha` (pasar el mapa; tipos) | S1, S9 | writer | `feat(panel): …` |
| T6 | F06: quitar la etiqueta `CONVERSACIÓN #id` y su prop; preservar párrafos del memo | S10 | inline | `fix(clients): …` |
| T7 | Stories con captura y capturas reales a 390 px y 1280 px | S11 | inline | (con T4/T5) |

## Log

L1. (2026-12-03) Pedido: continuar con U3 y explicar la decisión antes de tomarla. Respuesta del usuario, verbatim: «ok perfecto claro quiero continuar con U3. pero no estoy seguro sobre la desicion. puedes explicarla. para tomar la desicion en el siguiente turno?»

L2. (2026-12-03) Decisión del usuario, verbatim: «Elijo C: exposición aditiva de los campos capturados de la conversación correspondiente y renderer compartido con respaldo al texto original. Omitir campos ausentes; si no hay datos utilizables, conservar el texto. No sustituirlos por datos actuales de Customer, no modificar históricos ni usar otro llamado al modelo para dar formato. Mantener los demás bloques del resumen. F06 puede resolverse independientemente. Incluir pruebas de ambas rutas y validación visual desktop/mobile.»

L3. (2026-12-03) Refinamiento del usuario, verbatim: «Usar una lista explícita de campos permitidos en ambos endpoints. Normalizar los alias conocidos —por ejemplo, address/direccion— y definir cuál prevalece si aparecen ambos, evitando filas duplicadas. No exponer ni renderizar automáticamente claves desconocidas. Conservar el texto original como respaldo sin modificar los datos almacenados. Agregar pruebas de filtrado y normalización.»

L4. (2026-12-03) Consentimiento de worktree: opción «Worktree odd/captura-estructurada».

L5. (2026-12-03) Hechos verificados que fijan el diseño:
- El `summary` que consumen las dos tarjetas es prosa escrita por `app/chat/nodes/summary.py:117`; el mismo string va a `Conversation.summary` y `Case.summary`.
- `Conversation.captured_data` es JSONB (`app/models.py:337`) y ya se serializa en el hilo (`serializers.py:168`), con vocabulario heterogéneo: conviven `name/email/comuna/address/equipment/failure` y `telefono/direccion/tipo_equipo/urgencia`.
- El detalle de visita ya carga la fila `Conversation` (`app/panel/api/routes/appointments.py:186`).
- La ficha arma los casos a mano (`app/services/customers.py:784-802`) y ya carga las conversaciones del cliente (`:736-741`): no hace falta consulta extra.
- Tres aserciones de conjunto exacto de claves se rompen con una clave aditiva: `tests/functional/test_api_technician.py:296`, `tests/functional/test_api_clients.py:502-507`, `tests/integration/test_customers.py:298-304`.
- Superficie de validación visual: stories de `ClientFicha`, `AppointmentDetail` y `ClientMemories` en `web/src/stories/pages/`, con fixtures inline.
- Precedencia elegida: la clave canónica gana sobre el alias; `address` sobre `direccion`, porque `app/chat/nodes/capture.py:99-107` es el vocabulario canónico del backend.

L6. (2026-12-03) Evidencia de cierre.
- Backend: `bash scripts/test.sh db` sobre `test_api_technician.py`, `test_api_scheduling.py`, `test_api_clients.py` y `test_customers.py` → 146 pruebas en verde. RED observado revirtiendo solo los tres archivos de fuente con `git stash` (falla `assert case["captured"] == …`). `tests/unit/test_captured_fields.py` 5/5.
- Frontend: `npx vitest run` de la suite completa → 124 archivos, 1488 pruebas; `npm run build` (`tsc -b`) en verde.
- El gate `quick` local arrastra 12 fallos preexistentes (`test_routing_table`, `test_panel_memory_routes`) idénticos en `main` limpio: no son de esta rama.
- Validación visual: stories `CapturedData` en `AppointmentDetail` y `ClientFicha`; capturas a 320, 390 y 1280 px con Playwright/Chromium, más capturas por elemento. Filas en el orden del contrato en ambos consumidores y **cero desbordamiento medido** (`scrollWidth == clientWidth` en documento y en cada bloque).
- Hallazgo del propio proceso: la primera captura `fullPage` hizo parecer rota la tarjeta de memoria; la captura por elemento y la sonda de desbordamiento probaron que era la barra inferior fija superponiéndose, no un defecto de layout. No se "arregló" nada sano.
- Corte de slice: 466 líneas autoradas en 4 commits.
- Decisiones tomadas dentro de lo autorizado: la reserva al texto cubre el caso de mapa vacío y el de prosa legacy; el memo deja de ir en negrita porque el propio documento lo nombra como parte del problema de legibilidad. La decisión de no mostrar los campos cuando el resumen no trae el bloque quedó corregida en L7.

L7. (2026-12-03) Corrección pedida por el owner, verbatim: «Confirmá con una prueba qué ocurre cuando captured contiene campos válidos, pero summary está vacío o no incluye “Datos capturados”. Deben poder verse esos campos sin perder la prosa original. Si actualmente se ignoran, queda pendiente corregir ese caso.»
- Diagnóstico confirmado: se ignoraban en los tres escenarios, por construcción. Los rows solo se usaban dentro de un segmento ya parseado, y la rama sin segmentos retornaba antes de calcularlos.
- Fix (S12): los rows se calculan siempre. Si falta el bloque se inserta después de «Motivo» (o al inicio si no hay motivo); en la rama de prosa no parseada se muestra la prosa original más las filas; con resumen vacío, solo filas.
- Pruebas: las dos que fijaban la decisión anterior (`keeps legacy leading prose on the unchanged fallback path` y `does not invent a captured segment when the summary has none`) se reemplazaron por tres expectativas nuevas. RED observado en los tres casos antes del fix.

L8. (2026-12-03) Derivaciones pedidas por el owner antes de cerrar, todas verificadas:
1. **Tarjetas consumidoras.** `AppointmentDetail.tsx:289` montaba la tarjeta sólo con `summary` presente, así que el fix del componente no alcanzaba al resumen vacío: ahora monta cuando hay `summary` **o** filas utilizables, y el mapa vacío sigue sin montar tarjeta. `ClientFicha.tsx:515` pasaba `"—"` como resumen, que quedaba como guion suelto junto a las filas: ahora con captura presente va cadena vacía (solo filas) y el guion sobrevive únicamente cuando no hay nada.
2. **Mapa vacío o inválido.** Comportamiento anterior intacto: sin bloque nuevo, sin título vacío y sin párrafo vacío. Cubierto con `it.each` sobre `{}`, `null` y un mapa con solo claves desconocidas y valores en blanco.
3. **Sin duplicados.** Con el bloque ya presente, se afirma exactamente un `Datos capturados` y exactamente una fila por campo, y que el valor viejo del bloque ya no aparece.
4. **Validación visual de los casos nuevos.** Stories `CapturedWithoutSummary` y `CapturedWithLegacyProse` en `AppointmentDetail`, capturadas a 320, 390 y 1280 px: en resumen vacío el volcado da `prose=null` (sin párrafo hueco) y en prosa legacy la prosa se conserva literal junto a las filas. `scrollWidth == clientWidth` en documento y bloques: cero desbordamiento.
- Pruebas existentes ajustadas porque fijaban la expectativa vieja: en `AppointmentDetail` el fixture base ya trae campos capturados, así que la tarjeta ahora debe existir (antes se afirmaba su ausencia).

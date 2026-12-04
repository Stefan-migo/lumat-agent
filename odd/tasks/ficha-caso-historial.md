# ficha-caso-historial — U6 (F07) y U5 (F08 + F09)

Feature: edición de responsable y monto desde la tarjeta del caso, y paginación server-side de visitas y conversaciones en la ficha del cliente.
Fuente de specs: `odd/tasks/panel-fixes-inmediatos-source.md` (traspaso íntegro del 3 de diciembre de 2026, fichas F07, F08 y F09).
Worktree: `../lumat-agent-odd-ficha-caso-historial`, rama `odd/ficha-caso-historial`.
Base: `d110d19e9`.

## Specs

S1. F07 fix: «Agregar selector de responsable y edición de monto con guardar/cancelar, espera y error por campo. Reutilizar los handlers actuales y conservar el menú como acceso alternativo.»

S2. F07 aceptación: «Enviar solo el campo editado. Un campo omitido conserva su valor; null lo limpia. No sobrescribir estado ni responsable con datos viejos. Validar monto y conservar auditoría.»

S3. F08 fix: «Consultar el historial con orden starts_at descendente e id descendente como desempate. Implementar paginación del servidor con rango y total; reutilizar Pagination en desktop y mobile.»

S4. F08 límites: «Mantener próximas visitas independientes y con su orden operativo. No reclasificar como completadas las visitas antiguas que todavía están reservadas. Un selector de orden adicional es opcional.»

S5. F08 aceptación: «Con más de una página se puede recorrer todo el historial, sin repetir ni perder filas. Verificar empates de fecha, lista vacía, conteos y versión mobile. No cargar todo para recortar solo en el navegador.»

S6. F09 fix: «Paginar conversaciones del lado servidor y mostrar las recientes primero. Conservar "Abrir conversación". Ajustar la selección inicial: hoy presupone que el último elemento es el más reciente.»

S7. F09 recomendación: «Mantener una vista previa compacta con "Últimos 10 mensajes" y un acceso inequívoco a "Ver conversación completa". No construir un segundo visor completo dentro de la ficha.»

S8. F09 aceptación: «Recorrer más de 30 conversaciones sin una tabla interminable. Abrir el hilo correcto y volver conservando el contexto de la lista. Ninguna lectura cambia estado, responsable ni envía mensajes.»

S9. F09 fuera de alcance: «La eliminación de la vista previa no quedó decidida. No quitarla sin validar esa decisión. Tampoco modificar el archivado de casos: el usuario confirmó que funciona tras cerrar el caso.»

## Tasks

| ID | Tarea | Specs | Ruta | Commit |
| --- | --- | --- | --- | --- |
| T1 | F07 RED: pruebas del payload parcial y de la tarjeta (espera, error por campo, cancelar) | S1, S2 | inline | `fix(cases): …` |
| T2 | F07 GREEN: monto y responsable editables desde la tarjeta, reutilizando diálogo y selector | S1, S2 | inline | `fix(cases): …` |
| T3 | F07: contrato en `web/DESIGN_SYSTEM.md` y verificación visual 320/390/1280 | S1, S2 | inline | (mismo commit que T2) |
| T4 | F08: `customer_history` paginado (rango y total) con `starts_at, id` descendente | S3, S4, S5 | inline | `feat(panel): …` |
| T5 | F08: `Pagination` en la ficha, próximas visitas y reservadas intactas | S3, S4, S5 | inline | `feat(panel): …` |
| T6 | F09: conversaciones paginadas, selección inicial y vista previa de últimos 10 | S6, S7, S8, S9 | inline | `feat(panel): …` |

## Log

L1. (2026-12-03) Handoff heredado, verbatim: «F07 (U6) — responsable y monto editables en la tarjeta del caso. El diálogo «Definir monto» ya existe (ClientFicha.tsx:602) y el selector de responsable también (CaseActions.tsx:29,52-58): es acercarlos, no construirlos. La ruta acepta parciales y cases.py:281 distingue omitido de null con _UNSET.» y «F08 + F09 (U5) — paginación server-side de visitas y conversaciones, juntas. customers.py:722-830: conversaciones ascendentes sin límite (:736-741), visitas con order_by(starts_at, id) (:770). El frontend asume que el último elemento es el más reciente (ClientFicha.tsx:206). Reutilizar el primitivo Pagination; no reclasificar visitas antiguas reservadas ni tocar el archivado de casos.»

L2. (2026-12-03) Autorización del owner, verbatim: «U6 y después U5, mismo worktree» — F07 y luego F08+F09 en una sola rama, en slices separados, un commit por slice y PR encadenado si pasa de ~400 líneas.

L3. (2026-12-03) Worktree creado con consentimiento del owner: `rapso worktree create ficha-caso-historial --yes` → `../lumat-agent-odd-ficha-caso-historial`, rama `odd/ficha-caso-historial`.

L4. (2026-12-03) Gotchas heredados y vigentes: el worktree no hereda `node_modules`, `.venv`, `graphify-out/` ni `infra/.env`; el Graph Check lo ejecuta el padre desde el worktree principal y se lo informa a cada writer. Las pruebas con Postgres requieren que el owner ejecute `cp ../lumat-agent/infra/.env infra/.env && infra/test-db.sh up` en el worktree, porque la política bloquea rutas `.env*` para el agente. `bash scripts/test.sh quick` arrastra 12 fallos preexistentes idénticos en `main` limpio.

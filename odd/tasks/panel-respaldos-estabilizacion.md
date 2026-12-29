# Panel Respaldos F2 — estabilización previa a integración

Feature branch: `odd/panel-respaldos-f2` (worktree `../lumat-agent-odd-panel-respaldos-f2`). Local-only stabilization; no push/PR/merge/rebase/deploy/VPS/remote operations. Owner decision: NO-GO for publication in current state; only the authorized stabilization scope below.

## Specs

- **S1 — Reconciliación de hallazgos (Etapa 1).** «Identifica si las correcciones históricas atribuidas a F1 corresponden exactamente al incidente original de pantalla blanca de Stefan, recuperando el contexto y la evidencia del incidente.» / «Recupera y determina la disposición de los hallazgos CRITICAL del lineage rechazado review-16ebd9582f315988. Comprueba si permanecen presentes, fueron corregidos o quedaron invalidados.» / «Verifica efectivamente S4 R4-005 y S8 R1-001. No clasifiques como resuelto ningún hallazgo basándote en probabilidades.» / «Reconstruye los doce escenarios de autorización, revocación y transferencia exigidos por S17 desde sus fuentes originales y correlaciónalos con las pruebas existentes. No inventes requisitos ausentes.»
- **S2 — Bloqueante nuevo.** «Si aparece un bloqueante nuevo que exceda el alcance autorizado, informa antes de intervenir sobre él.»
- **S3 — S11 R1-002 y R1-003.** «Autorizo corregir: 1. S11 R1-002 y R1-003: aislamiento del entorno sintético, tratamiento de credenciales y protección de volúmenes preexistentes.»
- **S4 — S3 R3-002.** «2. S3 R3-002: liberación garantizada del slot de descarga ante cancelaciones.»
- **S5 — Regresiones relacionadas.** «3. Regresiones demostradas directamente relacionadas con estas correcciones.»
- **S6 — Disciplina de pruebas y aislamiento.** «Aplica RED → GREEN → REFACTOR con pruebas específicas y aislamiento efectivo.» / «No ejecutes verify_f2_containers.py hasta demostrar que sus mecanismos de aislamiento y limpieza son seguros. No utilices credenciales reales ni recursos de producción.»
- **S7 — Evidencia y experiencia de usuario (Etapa 3).** «Corrige las contradicciones documentales identificadas.» / «Consolida los advisories con estado, severidad, evidencia y disposición individual.» / «Completa las capturas mobile faltantes para error, historial, rotación y bloqueo.» / «Evalúa los problemas de scroll y accesibilidad.» / «Presenta la propuesta conceptual de GUI de recuperación externa solicitada en S20, sin implementarla.» / «Conserva evidencia reproducible y sanitizada de las verificaciones.»
- **S8 — Preparación de integración (Etapa 4).** «Realiza un análisis no mutante de integración contra la referencia local de origin/main. Distingue archivos modificados en ambas ramas, conflictos textuales reales y riesgos semánticos. No realices todavía el merge.» / «Revisa también la estrategia de PRs encadenados propuesta, asegurando que cada entrega sea funcional, verificable y respete el orden real de dependencias.»
- **S9 — Restricciones y cierre.** «Puedes realizar commits locales de las correcciones autorizadas en la rama existente de F2.» / «Conserva las evidencias y aprobaciones anteriores como registro histórico.» / «Aplica las verificaciones independientes correspondientes a los cambios de seguridad y concurrencia.» / «No realices push, PR, merge, rebase, deploy, acceso al VPS ni operaciones remotas.» / «No inicies F3.» / «No implementes el backlog completo de advisories ni nuevas funcionalidades.» / «Al finalizar, entrega un informe diferencial con hallazgos esclarecidos, correcciones realizadas, commits, pruebas ejecutadas, evidencia pendiente y bloqueantes restantes.»

## Tasks

- T1 — S1/S2: Etapa 1 reconciliation (F1 incident, rejected lineage CRITICALs, S4 R4-005, S8 R1-001, S17 12 scenarios). Route: parent + read-only explorers. Commit: docs(odd) entry only.
- T2 — S3/S6: S11 R1-002/R1-003 en `scripts/verify_f2_containers.py` (env sintético aislado, credenciales, volúmenes preexistentes) + tests unitarios RED→GREEN. Route: worker. Commit: fix(scripts).
- T3 — S4/S6: S3 R3-002 liberación garantizada del slot ante cancelación en `app/backup_gateway/app.py` + tests RED→GREEN. Route: worker. Commit: fix(backup-gateway).
- T4 — S5/S6: gates enfocados (gate + tests unitarios de los cambios; verify_f2_containers.py NO se ejecuta). Route: parent. Commit: —
- T5 — S9: verificación independiente (gentle-ai-verify) de los cambios de seguridad y concurrencia. Route: verifier subagent. Commit: —
- T6 — S7: contradicciones documentales, registro consolidado de advisories, capturas mobile faltantes, scroll/accesibilidad, propuesta GUI de recuperación externa, evidencia reproducible sanitizada. Route: parent/worker. Commit: docs.
- T7 — S8: análisis no mutante de integración contra origin/main + revisión de estrategia de PRs encadenados. Route: parent. Commit: docs.
- T8 — S9: commits locales y informe diferencial final. Route: parent. Commit: docs(odd).

## Log

- L1: (owner request, verbatim) F2: estabilización previa a integración — «He evaluado tu informe. Mi decisión es NO-GO para publicación en el estado actual. Autorizo una fase de estabilización local sobre el worktree existente de F2, manteniendo ODD, TDD, RDD y la trazabilidad correspondiente. No amplíes el alcance funcional.» [Etapa 1: reconciliación de hallazgos; Etapa 2: S11 R1-002/R1-003, S3 R3-002 y regresiones; Etapa 3: evidencia y UX; Etapa 4: análisis no mutante de integración; restricciones: commits locales, sin push/PR/merge/rebase/deploy/VPS, sin F3, sin backlog completo; informe diferencial final]. Ver el mensaje del owner en la sesión para el texto íntegro.

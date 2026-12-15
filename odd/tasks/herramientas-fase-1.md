# Herramientas Fase 1: leer configuración y verdad en el MCP

Primer slice del backlog de herramientas del asistente. Cierra dos huecos concretos: el asistente
puede escribir 26 claves de configuración con `settings.update` pero no tiene cómo leerlas, y el MCP
dice exponer 41 herramientas cuando publica 17.

## Specs

### S1 — `settings.read`

> "ok y que hay de lo que conversamos de agregar mas tools?"

> "Fase 1 chica: settings.read + fix capabilities MCP" — "Un slice corto: leer configuración vigente
> y arreglar el 41 vs 17 del MCP. Después seguimos con el resto."

Una herramienta nueva de lectura en `TOOL_REGISTRY`: `settings.read`, `read_only=True`,
`tier="default"`, solo admin (misma allowlist que `settings.update`/`settings.revert`), sin
aprobación. Lee las claves de `ASSISTANT_WRITABLE_SETTINGS` (las mismas 26 que el asistente puede
escribir y revertir) con su valor efectivo —el guardado, o el default de `SETTINGS_DEFAULTS`— y nunca
expone secretos (`notify.*`, `meta_pricing`, claves de API). Con `key` devuelve esa clave; sin `key`
devuelve todas; una clave fuera de la allowlist se rechaza con `ToolValidationError` legible. La
descripción deja claro que devuelve el valor vigente y que el cambio se hace con `settings.update`.

### S2 — `assistant.capabilities` por MCP dice la verdad

> "La pregunta abierta assistant.capabilities informa 41 (catálogo del asistente) mientras el MCP
> expone 17"

Cuando un cliente llama `assistant.capabilities` por MCP, la respuesta debe listar exactamente las
herramientas que esa conexión puede usar (el resultado de `tool_names_for`: catálogo cerrado ∩
allowlist de rol ∩ techo del proyecto), nunca las 41 del rol. El catálogo del MCP sigue cerrado en
las 17 herramientas de S11: `settings.read` no se agrega a `CATALOG_NAMES`. Un token de ejecución
fuera del catálogo sigue rechazado con el mismo error que hoy.

## Tasks

T1 | S1 | writer | aa5b88f1f + eeb12915b
T2 | S2 | writer | 1f1c73108
Doc | — | — | 4e6f8ffd0

## Log

L1: "ok y que hay de lo que conversamos de agregar mas tools?"

L2: Selección del owner: "Fase 1 chica: settings.read + fix capabilities MCP — Un slice corto: leer
configuración vigente y arreglar el 41 vs 17 del MCP. Después seguimos con el resto."

L3: Brief read-only (explorer, 15-12-2026): convenciones del registry — `ToolDefinition`
(`app/chat/assistant/tools/registry.py:1465-1505`), ejemplo read-only `cases.list` (`:1516`),
`ROLE_TOOL_ALLOWLIST` admin-only para `settings.*` (`:1751-1752`), `is_tool_allowed_for_role` fail
closed (`:1770-1778`), dispatch por kwargs (`:1895-1925`, `else` pasa `(session, parsed)`).
`get_setting` (`app/services/settings.py:647-655`) resuelve guardado > default > caller;
`ASSISTANT_WRITABLE_SETTINGS` (`:1508-1539`) son 26 claves sin secretos. Tests pinneados que
cambian al sumar una tool: `tests/unit/test_tool_tiers.py` (`DEFAULT_TOOLS`,
`EXPECTED_APPROVAL_TABLE`), `tests/unit/test_effective_config.py` (`DEFAULT_TOOLS`),
`tests/unit/test_assistant_tool_roles.py` (`ROLE_TOOL_EXPECTATIONS`),
`tests/functional/test_api_assistant_capabilities.py:108`, `tests/unit/test_assistant_tool_loop.py:744-802`
(presupuesto de evidencia con 42 líneas proyectadas), y `agent/registry.yaml:74-115` (whitelist admin
con cada nombre). MCP: `app/mcp/adapter.py:53-86` llama `execute_tool` sin `whitelist`;
`app/mcp/server.py:487` ya calcula `allowed = set(tool_names_for(...))` y valida membresía antes de
`call_tool` (`:514-523`); `_assistant_capabilities` (`registry.py:1437-1462`) reporta la whitelist
global del rol cuando `whitelist is None`. Fix: pasar `allowed` como `whitelist` al adaptador y de
ahí a `execute_tool`. Nota: `_TOOL_EVIDENCE_LIMIT = 12_000` (`budgets.py:9`) acota la evidencia; con
42 tools el test de presupuesto ya proyecta ese tamaño y debe mantenerse verde.

L4: Verificación y cierre del 15-12-2026. Verify independiente (mxnv9837-f-9iie): S1 y S2 PASS;
encontró un bloqueante colateral en `tests/unit/test_probe_tool_fixtures.py` (faltaba el fixture de
`settings.read` en `scripts/probe_assistant_tools.py`), corregido en eeb12915b junto con los
defaults efectivos de las 4 claves sin SETTINGS_DEFAULTS (vía getters de runtime) y la mención en
`agent/skills/assistant/tools.md`. Native review (RDD): aprobada y acknowledgeada, lineage
review-3aa076d694796f7f; 2 sugerencias advisory de readability (default=str y formato key: JSON) y
1 CRITICAL refutado por el refuter (R3-001 afirmaba tests pinneados sin actualizar; pasan). Full
suite de cierre: `pytest tests/ -p no:warnings` → 5191 passed en 873.54s, exit 0 (log
/tmp/gpX78pP0/full-fase1.log). Commits de la branch: 4e6f8ffd0, aa5b88f1f, 1f1c73108, eeb12915b.

L5: CI del PR #972 encontró un flake en `AgentChat.test.tsx` (mock posicional que al cruzar el POST
de aprobación con el fetch de `tool-policy` devolvía el payload equivocado y `result.message` era
undefined); corregido en a09a31f8a (mock ruteado por URL + guard en AgentChat para respuesta sin
message), re-review aprobada (review-3cef10194088d531). `origin/main` avanzó a 390827cbe; mergeado
en 411e73526 y candidato re-reviewado y aprobado (review-a9b52c2b96306cf2, 4 advisory no
bloqueantes; nota: el encoding de líneas no escapa U+2028/U+2029 — follow-up). Gates post-merge:
full backend 5197 passed en 933.02s (exit 0) y web build + 1698 tests Vitest passed. PR #972.

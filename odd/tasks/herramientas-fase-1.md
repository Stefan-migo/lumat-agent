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

T1 | S1 | writer | por commit
T2 | S2 | writer | por commit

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

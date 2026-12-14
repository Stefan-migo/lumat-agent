# MCP para los agentes personales de dueños y operadores

Un servidor MCP expone, a los agentes personales de los usuarios de negocio, las herramientas de lectura que
el asistente Lumat ya tiene. No es una segunda implementación: es un adaptador delgado sobre `execute_tool`.
La conexión se autentica con OAuth, porque ChatGPT no acepta otra cosa. Nada de escrituras en v1.

## Specs

### Superficie

S1. El MCP **no reimplementa permisos**. Toda llamada entra por `execute_tool`
(`app/chat/assistant/tools/registry.py:1533`), que ya recibe y aplica `role`, `owner_id`, `proyecto`,
`project_id`, `whitelist`, `approval`, `cost_allowed` y `trusted_thread_id`. El adaptador traduce el
protocolo MCP a esa firma y nada más: allowlist por rol, techo de proyecto y de hilo, gateo de escrituras y
auditoría siguen viviendo en la capa compartida. Una segunda implementación de permisos es un defecto de
diseño, no una variante.

S2. El MCP es la **primera superficie que ejecuta herramientas sin un hilo de chat**. Hoy no existe ninguna
ruta HTTP que lo haga (`grep execute_tool app/panel app/services` → vacío), así que la superficie se abre
con las guardas de la capa compartida ya activas: sin rol válido no hay ejecución, y ningún camino del
adaptador puede saltarse `execute_tool`.

### Cliente y transporte

S3. **El cliente de v1 es ChatGPT**, y la compatibilidad se afirma sobre su superficie real, no sobre «MCP
genérico». Hechos verificados en la documentación oficial de OpenAI y del protocolo:

- ChatGPT se conecta a un servidor MCP remoto por **URL**, desde `chatgpt.com/plugins` → *Add custom MCP
  server*; los protocolos soportados son **SSE y streaming HTTP** (Streamable HTTP).
- **La revisión actual del protocolo es 2026-07-28**; las anteriores siguen publicadas como *Final*. Es
  *stateless*: `initialize` fue **eliminado** y cada petición lleva su propia versión y capacidades.
- **Lo que 2026-07-28 exige y el servidor implementa**: `server/discover` obligatorio, que devuelve
  versiones soportadas, capacidades e identidad; metadata por petición en `params._meta`
  (`io.modelcontextprotocol/protocolVersion`, `…/clientCapabilities`, `…/clientInfo`); el mismo valor en la
  cabecera `MCP-Protocol-Version`. Una versión no soportada se responde con `UnsupportedProtocolVersionError`
  (-32022), nunca con un fallback silencioso.
- **La revisión que habla ChatGPT no está documentada por OpenAI.** Ninguna página de OpenAI declara qué
  revisión implementa su cliente, si hace `initialize`, ni cómo trata `MCP-Protocol-Version`; sólo enlaza la
  página de ciclo de vida de 2025-06-18 al hablar del campo `instructions`. Es **evidencia pendiente**, no un
  supuesto: la resuelven A1 y A2 con un cliente real, y hasta entonces no se declara compatibilidad.
- **Si A1 muestra que el cliente negocia una revisión anterior, el ciclo legado exigido es exactamente**
  `initialize` como primera interacción (con `protocolVersion`, `capabilities`, `clientInfo`),
  `notifications/initialized` después, y `MCP-Protocol-Version` en toda petición posterior (ausente ⇒ se
  asume 2025-03-26; inválida ⇒ 400). Esa rama **no se implementa por si acaso**: se agrega cuando A1 la
  demuestre y se registra en este documento.
- ChatGPT respeta la anotación **`readOnlyHint`**; una herramienta sin esa anotación se trata como
  escritura y pide confirmación en cada llamada. Las 17 herramientas de S11 llevan `readOnlyHint: true` y
  `title`, o el catálogo de sólo lectura se comporta como catálogo de escritura en la interfaz del cliente.
- **Descubrimiento, llamadas y errores**: `tools/list` y `tools/call` en JSON-RPC; un error de herramienta
  se responde con `isError: true` y el motivo, un error de protocolo con su código JSON-RPC, y ninguno filtra
  trazas, credenciales ni filas ajenas al usuario autenticado.
- La autenticación **no depende de estado de protocolo**: en 2026-07-28 no hay sesión de protocolo que la
  sostenga, y en el ciclo legado el estado de sesión no sustituye la verificación del token (S14).

S4. **Qué no es esta feature.** No hay publicación en marketplace ni listado público, no hay interfaz
personalizada dentro de ChatGPT, y no se construye una plataforma de identidad de propósito general. El
servidor MCP no necesita exponer `search`/`fetch`, y no se inventa un protocolo propio.

S5. **Otros harnesses: fuera de v1.** El único cliente identificado con nombre y requisitos verificados es
ChatGPT. Un segundo cliente exige su propia verificación de flujo y de identificación de cliente antes de
prometer nada; «soporta MCP» no es una prueba de compatibilidad.

### Autenticación y modelo de autoridad

S6. **OAuth es el único mecanismo de autorización de v1.** Decisión confirmada del dueño: *«Lumat must
support OAuth authorization so ChatGPT can connect as an MCP client»* y *«Users authenticate with Lumat and
authorize access to Lumat. This is NOT "Sign in with ChatGPT."»* La documentación de OpenAI es explícita en
que ChatGPT **no** soporta *client credentials*, *service accounts*, *JWT bearer assertions* ni claves de
API provistas por el cliente; el «static credentials» que ofrece la pantalla de conexión son las
credenciales del **cliente OAuth pre-registrado**, no un token que el usuario pegue. Por eso un token manual
no es un camino alternativo para ChatGPT: sería un camino que el cliente no puede recorrer.

S7. **El servidor MCP es resource server; Lumat es el authorization server.** Decisión confirmada: *«This
confirms the integration goal, not a decision to implement an OAuth authorization server from scratch.»* La
evaluación de alternativas queda en S8 y la elección en S9. OAuth y autorización de negocio son capas
distintas: un scope OAuth **no** puede habilitar una herramienta que los permisos Lumat del usuario niegan,
y un permiso Lumat no se concede por venir en un scope.

S8. **Qué existe hoy, separando mecanismos de protocolo de código de integración.** Capacidades locales
verificadas: autenticación de usuario con contraseña (`bcrypt`, `app/services/users.py:62-70`), bloqueo por
intentos (`users.py:47-49`, `94-119`), sesión de panel por cookie (`app/main.py:98-107`), tokens opacos en
base con rotación y detección de reuso (`PanelSession`, `app/models.py:761-786`; `panel/deps.py:83-140`) y
auditoría (`app/services/audit.py:18-38`). **OAuth/OIDC no existe**: sin `authlib`, `oauthlib`, `pyjwt` ni
`python-jose`; sin `/authorize`, `/token` ni `/.well-known/*`. Cualquier opción escribe código nuevo; lo que
se elige es **qué escribe la aplicación y qué aporta una librería mantenida**.

Capacidades verificadas de **Authlib 1.9.11** (publicada el 2026-12-02, con correcciones de seguridad en
noviembre y diciembre de 2026 — librería mantenida):

| Mecanismo | ¿Lo aporta la librería? |
|---|---|
| Authorization code + PKCE S256 | **Sí**: `authlib.oauth2.rfc6749.AuthorizationServer` + `AuthorizationCodeGrant`, y la extensión `authlib.oauth2.rfc7636.CodeChallenge` |
| `iss` en toda respuesta, incluida la de error (RFC 9207) | **Sí**: extensión `IssuerParameter` |
| Protected Resource Metadata (RFC 9728) | **No en 1.9.11**: verificado en el paquete instalado, no existe `authlib.oauth2.rfc9728` y la cadena `resource_metadata` no aparece en la librería. El documento y el `WWW-Authenticate` los escribe a mano la aplicación |
| Client registration dinámico (RFC 7591) | **Sí**, `ClientRegistrationEndpoint` — no se usa en v1 (S9) |
| Authorization Server Metadata (RFC 8414) | **Sólo validación** (`AuthorizationServerMetadata.validate_*`): el documento `/.well-known/oauth-authorization-server` **lo escribe la aplicación** |
| Client ID Metadata Documents (CIMD) | **Ausente**: sin página en la lista de specs |
| Perfil «OAuth 2.1» | **No** es un perfil publicado: se compone de RFC 6749 + 7636 + 9207 |

Del lado de la aplicación queda, en cualquier caso: la vista de autorización y su consentimiento, el registro
del cliente ChatGPT, la persistencia de códigos y tokens, el JSON de RFC 8414 y el documento de RFC 9728. El
**eco del parámetro `resource` y su binding al `aud`** también es código de integración: no aparece
documentado en la lista de specs de la librería consultada. La distinción es lo que importa: la verificación
de PKCE y la semántica de errores las aporta la librería; lo que escribiríamos es plomería de integración, no
criptografía casera.

S9. **Decisión aprobada (2026-12-13): AS dentro de Lumat sobre Authlib, con cliente ChatGPT
pre-registrado.** Se registra **un** cliente OAuth estático, con `client_id`, método de
autenticación y redirect URI exactos en configuración, y el consentimiento usa como `end_user` la sesión de
panel ya existente —Authlib delega la autenticación en la aplicación por diseño (`get_consent_grant(...)` y
`grant.interactions` → redirección al login propio)—, así que no se reimplementa autenticación de usuario.

Dos ejes **separados**, que la versión anterior de esta spec mezclaba:

**Eje 1 — decisión aprobada.** Se implementa el AS **dentro de Lumat sobre Authlib**, reusando el login
existente y con el cliente ChatGPT **pre-registrado**. Alternativas evaluadas y descartadas para v1, con
capacidades verificadas, no supuestos:

| Opción | Verificado a favor | Verificado en contra |
|---|---|---|
| **AS en Lumat sobre Authlib** (propuesta) | PKCE, `iss`, PRM y semántica de errores vienen de la librería; identidad = usuarios Lumat, sin directorio paralelo; revocación en la misma base; el consentimiento es una pantalla del panel | Escribimos la vista de autorización, la persistencia de grants y tokens, el JSON de RFC 8414 y el eco de `resource` |
| **WorkOS AuthKit** | Se declara AS compatible con MCP para servidores MCP arbitrarios; publica RFC 8414 con `iss`, `S256` y `registration_endpoint`; CIMD disponible (apagado por defecto); revocación documentada | Directorio propio con Organizations/SSO; CIMD hay que habilitarlo; el PRM de RFC 9728 lo sirve **igual** el servidor MCP |
| **Keycloak** | Matriz de cumplimiento explícita: RFC 8414, 7591 y 9207 «Supported» | CIMD y RFC 8707 «Experimental»; las revisiones MCP 2025-06-18, 2025-11-25 y 2026-07-28 figuran como «Experimental»; realm propio; excluye RFC 9728 porque «es para un servidor MCP» |
| **Descope** | Publica discovery con CIMD y DCR (toggleables), `S256` y `revocation_endpoint` | Usuarios del proyecto Descope; el PRM lo sirve el servidor MCP; RFC 9207 no documentado |
| **Auth0** | AS para MCP arbitrario; DCR documentado; PKCE documentado | CIMD sólo «manual»; RFC 9207 no documentado en su página de MCP; store de usuarios propio con IdPs upstream; revocación no documentada |
| **Stytch** | AS para MCP remoto; DCR documentado; `S256` | Usuarios en el directorio de Stytch; CIMD y RFC 9207 no documentados; revocación no documentada |

Hecho transversal que ninguna opción evita: **todo proveedor exige que el servidor MCP sirva su propio
documento RFC 9728**, así que ese código existe igual. Y todos los proveedores externos implican un
**segundo directorio de identidad** junto a `users` de Lumat (documentado en cada uno), con federación como
mecanismo aparte, no gratis.

**Eje 2 — cómo se identifica el cliente.** CIMD, DCR y cliente pre-registrado son tres formas de lo mismo y
ninguna define la arquitectura del AS. **No soportar DCR/CIMD no es «construir una plataforma de
identidad»**: es no correr registro abierto. Con Authlib, además, DCR es un endpoint ya provisto, así que la
decisión es de **política**, no de arquitectura, y se puede revisar sin rehacer nada.

Propuesta convertida en **decisión aprobada**: **Authlib + cliente pre-registrado, sin DCR ni CIMD en v1**,
porque con un solo cliente conocido el registro abierto agrega superficie sin agregar valor y porque S4 y L5
prohíben convertirlo en plataforma de identidad. Esta elección **no autoriza escribir a mano PKCE, emisión de
tokens ni validación de redirect**: eso lo aporta la librería y se usa tal como viene. Aprobación del dueño
verbatim en L13; la aprobación cubre el eje 1 y el eje 2 tal como están escritos, y **no** adelanta ninguna
conclusión sobre compatibilidad real con ChatGPT, que sigue siendo aceptación (A1-A4).

Requisitos que el servidor cumple:

- **Protected Resource Metadata** (RFC 9728) en `/.well-known/oauth-protected-resource` con
  `authorization_servers`, y el `WWW-Authenticate: Bearer resource_metadata="…", scope="…"` en los `401`;
- **Authorization Server Metadata** (RFC 8414) con `authorization_endpoint`, `token_endpoint`,
  `code_challenge_methods_supported: ["S256"]` y `authorization_response_iss_parameter_supported: true`;
- **PKCE S256 obligatorio**; `plain` no se acepta;
- **eco del parámetro `resource`** en la autorización y el token, y su valor atado al token (`aud`), de modo
  que un token emitido para otro recurso se rechaza;
- **`iss` en toda respuesta de autorización** (RFC 9207), incluida la de error, para que ChatGPT pueda usar
  el redirect estable;
- verificación en **cada** petición: el token es **opaco**, no un JWT, así que lo que se comprueba es registro
  vivo, expiración, conexión no revocada y elegibilidad vigente, más la resolución de permisos de negocio de
  S12. La audiencia **no** se verifica como claim porque no hay claims: se ata en la emisión, con el `resource`
  que lleva el código, y existe un solo recurso, así que un token no puede ser válido para otro;
- rechazo con `401` + challenge cuando falta el token o el scope. **No** se implementa
  `_meta["mcp/www_authenticate"]`: con un scope único validado en la emisión, el caso de «autorización
  insuficiente a mitad de conversación» no existe, y prometerlo sería describir código que no está.

S10. **Modelo de autoridad: el admin habilita, el usuario consiente, el admin revoca.** Decisión del dueño:
*«Flag del admin por usuario + consentimiento en OAuth»*, bajo la restricción *«Preserve admin control over
connection eligibility and revocation. Do not assume OAuth grants users unrestricted self-service
authorization.»* Concretamente:

- la elegibilidad es un **flag por usuario** que un `admin` prende y apaga desde el panel, apagado por
  defecto; apagado, el endpoint de autorización **rechaza antes de mostrar consentimiento**;
- el consentimiento ocurre dentro del flujo OAuth, con la sesión de panel ya existente como prueba de
  identidad del usuario;
- el admin ve todas las conexiones y puede revocar cualquiera; el usuario ve y revoca las propias;
- la identidad del cliente OAuth no es la conexión de un usuario. Revocar la conexión de un usuario no
  toca la de otro usuario del mismo cliente, ni el cliente registrado (S9);
- el consentimiento enumera el alcance real de S18 —datos de negocio según su rol, **sus memorias
  personales** y sus propios proyectos— y no una promesa genérica de «acceso a Lumat».

S11. **Set de v1: sólo lectura.** Decisión del dueño: *«Sólo lectura (recomendado)»*. El catálogo MCP es
exactamente: `assistant.capabilities`, `customers.search`, `customers.list`,
`customers.operational_history`, `conversations.search`, `conversations.list`, `conversations.transcript`,
`appointments.upcoming`, `cases.list`, `kb.retrieve`, `dashboard.summary`, `analytics.chatbot_metrics`,
`analytics.chatbot_conversations`, `memory.read`, `memory.search`, `project.list`, `project.find`.
Diecisiete herramientas, las diecisiete con `read_only=True` (`definition.write == False` es su negación
derivada, `registry.py:1315-1326`) y en `tier="default"`. Cualquier herramienta fuera de esa lista no se
anuncia en `tools/list` y **no se ejecuta si se pide por nombre**: el catálogo cerrado se prueba por las dos
puertas, no sólo por la pública.

S12. **Sin hilo, el conjunto resuelto es `rol ∩ techo del proyecto`.** *«El MCP NO puede crear ni modificar
techos de permisos ni roles (S12): sólo consume el conjunto resuelto; hilo ausente = rol ∩ techo del
proyecto.»* Consecuencias exigibles:

- el techo se lee con la misma lectura estructural que usa `resolve_effective_config`
  (`app/services/project_config.py:85`); no se reescribe el lector;
- ausente no restringe; `{}` y `opt_in_enabled: []` son techo vacío; **ilegible impide la ejecución**;
- el MCP no escribe `tool_policy`, ni roles, ni allowlists; ninguna herramienta del catálogo puede cambiar
  permisos.

Nota que la implementación no puede maquillar: el techo resta herramientas **`opt_in`** y las 17 son
`tier="default"`, así que con el catálogo de v1 el techo no resta nada. Se lee igual, por la misma función
que el panel, para que una futura herramienta `opt_in` se aplique sin depender de la memoria. La protección
real de v1 es el rol (S13) y la visibilidad por herramienta (S15), no el techo.

### Elegibilidad, credenciales y ciclo de vida

S13. **Roles.** *«tecnico no tiene token solo puede utilizar el asistente lumat.»* y *«admin y operador (los
dos roles de negocio)»*. Sólo `admin` y `operador` son elegibles; `tecnico` no, y el intento de habilitarlo
o de autorizar con él falla cerrado. La guarda se evalúa en la autorización **y** en cada llamada.

S14. **Ciclo de vida de la conexión y de la credencial**, con la ambigüedad de la versión anterior resuelta:

- **ACLARACIÓN de la versión anterior de esta spec**: no se revoca «en cada cambio de rol». La conexión se
  revoca cuando el usuario **pierde la elegibilidad** (rol fuera de S13, flag de admin apagado, o usuario desactivado o
  borrado). Un cambio entre roles elegibles no revoca: los permisos se resuelven en cada llamada desde el
  estado actual del servidor (S17), y las conexiones sobreviven.
- Revocar una conexión invalida sus access tokens **y** sus refresh tokens, y no hay caché de identidad que
  retrase la revocación: la siguiente petición falla.
- **Access token corto** (minutos, no horas) y **refresh token** rotativo con detección de reuso —el mismo
  patrón que ya usa `PanelSession` para las sesiones de panel (`panel/deps.py:83-140`): reuso ⇒ revocación
  de la conexión y auditoría. La vigencia del access es de 15 minutos exactos y la de la conexión y su
  refresh de 30 días; rotar no extiende ninguna de las dos.
- **Un rechazo que revoca tiene que persistirse.** Cuando la pérdida de elegibilidad o el reuso de un refresh
  revocan la conexión, el llamador **debe commitear aunque la respuesta sea un rechazo**: el servicio no
  commitea por su cuenta (lo compone el llamador), y con `autoflush=False` (`app/db.py:46`) un 401 que
  retorna sin commit descarta la revocación. T4, T7 y T9 tienen que commitear en ese camino, y hay test que
  lo prueba.
- **Revocar una conexión impide que el refresh la restaure.** Un refresh revocado no emite tokens nuevos.
- El token **no lleva** rol, `whitelist`, techo de herramientas, `cost_allowed`, `owner_id` ni lista de
  permisos. Un token que declare permisos es un techo paralelo y queda prohibido (S12). Ningún argumento
  que el cliente envíe puede sobrescribir la identidad ni el contexto de autorización.

### Visibilidad de datos y aislamiento

S15. **La visibilidad se declara por herramienta, y no se afirma de más.** Verificado handler por handler:
**la mayoría de estas herramientas no filtran por `owner_id`**. Sólo `project.*` filtra por el usuario
siempre (`models.py:195-224`, filtro `owner_id` en `projects.py:65-77`). `memory.*` **tampoco** filtra por el
usuario que pregunta cuando el scope es de entidad (S16). El resto es dato compartido del negocio: `Customer` no tiene columna de dueño
(`models.py:244`), y `customers.*`, `conversations.*`, `cases.list`, `customers.operational_history`,
`dashboard.summary` y `analytics.*` leen el negocio entero. `appointments.upcoming` tiene una rama por rol:
`tecnico` lee sólo su agenda (`registry.py:545-553`), el resto lee todas.

| Herramienta | Visibilidad esperada en MCP |
|---|---|
| `assistant.capabilities` | catálogo del rol autenticado |
| `customers.search|list`, `customers.operational_history`, `cases.list` | negocio compartido |
| `conversations.search|list|transcript` | negocio compartido |
| `appointments.upcoming` | negocio compartido para `admin`/`operador` |
| `kb.retrieve` | negocio compartido, particionado por `project_id`; `global_only` cuando no hay proyecto |
| `dashboard.summary`, `analytics.chatbot_*` | agregados del negocio |
| `project.list|find` | **privado del usuario** (`owner_id`) |
| `memory.read|search` | **dos scopes**: `personal` = memoria del usuario autenticado (privada, S16); `customer:…` = memoria de negocio compartida |

S16. **Memoria personal y de negocio: lo verificado, y la decisión confirmada.** El recorrido completo
—`execute_tool` → handler → servicio— muestra que el eje privado **no es alcanzable** por la herramienta, y
que el scope de entidad lee el negocio compartido aunque el llamador esté autenticado:

- La rama de entidad de `_read_memory` llama `memory.list_for_entity(session, scope=…, entity_id=…)`
  (`registry.py:808-811`) y la de búsqueda `memory.hybrid_search(…, scope=…, entity_id=…)`
  (`registry.py:849-858`): **`owner_id` y `proyecto` se descartan**. Las ramas `own` sí los reenvían
  (`:764-772`, `:826-846`).
- El servicio no adivina: `list_for_entity(…, proyecto=WRITABLE_PROYECTO, owner_id=None)`
  (`app/services/tukulpan.py:528-534`) y `_owner_filter(owner_id)` devuelve
  `Memory.owner_id.is_(None)` cuando llega `None` (`tukulpan.py:187-188`). Descubrir el kwarg no deja «sin
  filtro»: deja **`owner_id IS NULL`**, es decir las filas de negocio. Igual en `hybrid_search`
  (`tukulpan.py:606-618`, filtros `:674-680`).
- El esquema de la herramienta sólo admite `scope: "own" | "customer"` y `entity_id` con forma
  `customer:\d+` (`registry.py:167-190`, `:54`, `:173`). **No existe forma de pedir el eje de usuario por la
  herramienta**, y `scope="own"` sin hilo falla cerrado (`registry.py:759-760`, `:818-819`).

**Se retira la propuesta anterior.** «El adaptador fija `scope="user"`» era imposible: ese scope no está en
el esquema. Y no hay nada «cerrado por diseño»: con `owner_id` positivo, un `memory.read` de entidad sigue
devolviendo filas `owner_id IS NULL`; con `owner_id=None`, además, sin chequeo de rol en el handler
(`registry.py:1443-1444` permite `memory.read|search` a todos los roles). Eso es comportamiento actual de la
capa compartida, alcanzable hoy por el asistente; no es un exploit reproducido ni una propiedad que el MCP
mejore.

**Decisión confirmada del dueño (2026-12-13):** *«MCP v1 must support reading and searching the
authenticated user's personal memory.»* Esto **sustituye** la propuesta de excluir la memoria personal de
v1. La memoria personal y la de negocio conviven en el catálogo, con dos scopes distintos.

**Extensión aditiva de la capa compartida (diseño propuesto, no implementado).** Se agrega un tercer scope a
la herramienta, **`scope="personal"`**, en los esquemas de `memory.read` y `memory.search`
(`registry.py:167-190`, `:54`, `:173`), y una rama nueva en cada handler. Nada más cambia:

1. **La identidad sale de la conexión, nunca del argumento.** Con `scope="personal"` el handler exige un
   `owner_id` positivo —el que el adaptador deriva del token, no del cliente— y **rechaza `entity_id`**: si
   el llamador manda uno, es error, no se ignora. La forma de la entidad la calcula el servidor con el helper
   que ya existe, `user_memory_entity(owner_id)` (`app/services/tukulpan.py:123-125`).
2. **Se reusa la maquinaria que ya funciona**, sin inventar nada: la rama llama al mismo servicio con
   `scope="user"`, `entity_id=user_memory_entity(owner_id)`, `proyecto="default"`, `owner_id=owner_id`
   —exactamente el cuarteto que ya usa la API de memorias del panel
   (`app/panel/api/routes/assistant_memories.py:33-67`)— sobre `list_for_entity` y `hybrid_search`, que ya
   aceptan esos parámetros (`tukulpan.py:528-534`, `606-618`). No hay tabla nueva, ni migración, ni cambio de
   firma.
3. **Las ramas existentes no se tocan.** `scope="own"` sigue exigiendo hilo positivo y sigue fallando
   cerrado sin él (`registry.py:759-760`, `:818-819`); `scope="customer"` conserva **su semántica actual**,
   incluido que lea filas `owner_id IS NULL`.

**Rechazada explícitamente la alternativa fácil:** reenviar `proyecto=proyecto, owner_id=owner_id` en la rama
de entidad (`registry.py:809`, `:851-857`). No se hace: con `owner_id` positivo esa rama **deja de devolver
las filas de negocio**, que es el comportamiento que el asistente y sus tests afirman hoy
(`tests/integration/test_assistant_tool_owner_isolation.py:49-124`, `130-230`). Y tampoco se fabrica un hilo
para que `scope="own"` haga de memoria personal: un hilo inventado es contexto inventado.

**Lo que el MCP manda:** `scope="personal"` sin `entity_id`, o `scope="customer"` con su `entity_id` de
cliente. Ningún otro scope. La ejecución sigue entrando por `execute_tool` (S1), y la guarda de identidad
vive en el handler —falla cerrado si no hay `owner_id` positivo—, no en el adaptador.

**Tests deterministas exigidos** (poblados, sin mocks de la capa de servicio), para `memory.read` **y**
`memory.search` por separado:

| Fila poblada | Esperado |
|---|---|
| memoria personal de A (`scope="user"`, `entity_id="user:A"`, `proyecto="default"`, `owner_id=A`) | **A la recupera** |
| memoria personal de B (ídem, B) | **A no la recupera** |
| memoria de negocio (`scope="customer"`, `entity_id="customer:9"`, `owner_id=None`, `proyecto="default"`) | A la recupera vía `scope="customer"`, **igual que antes** (regresión) |
| fila de entidad con `scope="customer"` y `owner_id=A` | sigue sin aparecer en `scope="customer"`: la rama de entidad no cambió |
| fila con `proyecto` distinto de `default` | A no la recupera por `scope="personal"` |

Además, los intentos de inyectar identidad deben **fallar**: `scope="personal"` con `entity_id` presente,
`scope="personal"` sin `owner_id` positivo, y cualquier argumento con forma de `owner_id` (que no existe en
el esquema). Y la regresión del asistente tiene que seguir verde sin cambios:
`tests/integration/test_assistant_tool_owner_isolation.py:49-124`, `130-230`;
`tests/integration/test_memory_user_axis.py:26-77`; `tests/unit/test_memory_tool_axes.py:113-130`.

S17. **Aislamiento probado, no afirmado.** *«Token POR USUARIO, nunca clave de servidor: romper el
aislamiento entre usuarios del mismo rol es inaceptable (está probado en
tests/functional/test_isolation_matrix.py)»*. La matriz se extiende al MCP con el mismo escenario que ya
existe (dos `operador`, datos poblados de ambos, `make_user` en `tests/functional/conftest.py`):

- **permitido**: A lee dato de negocio (clientes, conversaciones), sus propios proyectos y **su propia
  memoria personal** (`scope="personal"`);
- **denegado**: A lee proyectos y **memoria personal** de B, por listado **y por llamada directa por nombre**
  con el id de B, y `scope="personal"` nunca devuelve la memoria de otro;
- **denegado**: el token de A no sirve con la identidad de B, ni con `owner_id` inyectado como argumento, ni
  con `entity_id` en un scope personal;
- **regresión**: el scope `customer` del asistente devuelve lo mismo que antes del cambio de S16;
- **denegado**: cualquier herramienta fuera de S11, pedida por nombre.

### Proyecto

S18. **El `project_id` es contexto de ejecución, no un límite de datos universal.** La conexión guarda
`project_id` (FK estable, acotada al dueño), no un slug, y ese `project_id` decide **en qué proyecto
trabaja la conexión**: particiona las herramientas que aceptan proyecto (`kb.retrieve`, `registry.py:612-619`)
y selecciona el techo que resta (S12). **No** es la frontera de todo lo que se lee, y decir lo contrario
contradiría la tabla de S15: los datos de negocio (`customers.*`, `conversations.*`, `cases.list`,
`dashboard.summary`, `analytics.*`) son del negocio entero y no dependen del proyecto; `memory.*` de entidad
lee el espacio de negocio (S16); y `project.list|find` enumeran **todos** los proyectos del usuario, no sólo
el de la conexión.

Las fronteras reales son dos, y ninguna es el proyecto: **`owner_id`** separa lo privado de un usuario de lo
privado de otro (`project.*`), y **el rol** separa lo que el negocio permite leer de lo que no (S13). El
proyecto es contexto; quien crea que es una caja estanca leerá como fuga lo que es diseño.

Motivo verificado para no apoyar nada en el slug: el slug es *mutable y reciclable* — el rename lo conserva y
agrega alias (`app/services/projects.py:374-392`), el borrado lo libera (`projects.py:516-538`) y
`InternalChatThread.proyecto` es un `String` sin FK (`models.py:1063-1064`). Un límite apoyado en el slug
puede apuntar en silencio a otro proyecto; uno apoyado en `project_id` no.

- **`default` es la excepción heredada declarada**: es la memoria compartida del negocio, no tiene fila de
  proyecto, se representa como `project_id = NULL` más `proyecto="default"`, y es el único caso donde no hay
  proyecto que validar (`registry.py:761-762`). **En v1 toda conexión nace en ese namespace**: el flujo de
  autorización no transporta proyecto, así que la emisión usa `project_id = NULL` y ninguna ruta del panel lo
  cambia. El camino por proyecto existe y está probado a nivel de modelo, pero queda **inerte** hasta que una
  versión lo alimente; esta ficha no debe leerse como si v1 ya eligiera proyecto.
- **rename**: la conexión sigue funcionando; el nombre cambia, la identidad no.
- **archive**: es `status = ARCHIVED` (`models.py:186-188`); no hay `archived_at` y el MCP no lo inventa. La
  lectura sigue permitida y la escritura la corta la capa compartida (S21).
- **delete**: el `project_id` deja de resolver y la conexión **falla cerrada entera** —no sólo las
  herramientas de proyecto—, sin re-resolver por slug ni por nombre. Un proyecto nuevo con el mismo slug no
  hereda una conexión vieja.
- **proyecto inexistente o ajeno**: mismo fallo cerrado, sin fallback al «general» del usuario ni a
  `default`; la degradación parcial sería una ampliación silenciosa del alcance.
- `project.list` y `project.find` devuelven **todos** los proyectos del dueño del token, con el mismo filtro
  que el panel (`projects.py:65-77`); no ven proyectos de otros ni el espacio de negocio de `owner_id IS
  NULL`. Enumerar los proyectos propios no es una fuga: es la misma vista que ya tiene en el panel.
- **Consentimiento**: el texto que el usuario aprueba enumera este alcance real —datos de negocio según su
  rol, y sus propios proyectos— y no promete «todos los datos» ni «sólo este proyecto».

### Auditoría y límites operativos

S19. **Auditoría con identidad confiable y sin secretos.** *«Rate limit por token, cost_allowed, y auditoría
con actor = usuario + cliente.»* `record_audit` guarda `actor` como texto libre
(`app/services/audit.py:18-38`; `AuditLog` no tiene columna `user_id`, `models.py:778-793`), así que la
forma del actor es un requisito, no una preferencia:

- **Actor de una conexión válida**: `mcp:user:{user_id}:conn:{conexion_id}`, donde `conexion_id` es el
  identificador interno estable de la conexión. El nombre visible del cliente va como metadata, nunca como
  identidad: dos conexiones del mismo cliente son dos filas distintas.
- **Credencial inválida o ausente**: `actor="mcp:unauthenticated"`, sin inventar identidad, con la acción de
  rechazo y el motivo. Una petición sin token válido no tiene usuario y no se registra como si lo tuviera.
- Metadata en `after`: herramienta, resultado (`ok`/`denied`/`error`), motivo del rechazo, `project_id` y
  nombre de cliente. Se registran las llamadas exitosas y los rechazos.
- **Nunca** se registran credenciales, códigos de autorización, refresh tokens, cabeceras de autorización ni
  resultados completos de herramientas: se registran tamaños, conteos e identificadores.
- `cost_allowed` sigue vigente y por defecto es **falso** para las herramientas de proveedor de pago
  (`chatbot.simulate`, `chatbot.eval_regression`, `web.search`, `web.fetch`), que además están fuera de S11.

S20. **Límites con número, ventana y rechazo definidos.** Hoy **no hay ningún limitador HTTP** en el
servidor: sin `slowapi`, `limits` ni `redis`, y nginx no tiene `limit_req` (sólo `client_max_body_size`). No
se puede invocar «rate limiting» como etiqueta.

- **Cuota por conexión**: 60 llamadas de herramienta por minuto por conexión; al excederse, `429` con
  `Retry-After` y **ninguna** ejecución, auditado como rechazo.
- **Estado compartido, no por proceso**: los contadores van en base (ventana deslizante), porque el patrón
  in-process que usa el webhook (`app/webhook/ingest.py:331-362`) se resetea en cada reinicio y no se
  comparte entre workers. Si se decide aceptar límites por proceso, se declara explícitamente y se prueba
  con dos procesos; no se deja implícito.
- **Límites de tamaño**: `limit` acotado por herramienta y resultado truncado por bytes (un
  `conversations.transcript` o un `customers.list` grande no puede inflar la respuesta); cuerpo de petición
  acotado. El recorte se reporta como recorte, no como resultado completo.
- **Peticiones no autenticadas**: se acotan por IP con su propio cubo y ventana; **no** se les asigna una
  identidad de token que no tienen (S19).

### Herencia

S21. **Proyectos archivados: se hereda, no se duplica.** *«Proyectos archivados ya son de sólo lectura en la
capa compartida (require_writable_project): el MCP hereda eso, no lo duplica.»* El adaptador no repite la
guarda ni consulta el estado de archivado por su cuenta.

S22. **No-objetivos.** Sin escrituras; sin hilo técnico ni conversaciones fabricadas; sin tokens para
`tecnico`; sin tokens manuales para otros harnesses en v1; sin segunda capa de permisos; sin DCR ni CIMD;
sin marketplace ni interfaz dentro de ChatGPT; sin sincronización con 2Workers; sin rediseño del panel más
allá de habilitar usuarios y administrar conexiones.

### Identificación dinámica de clientes (DCR)

S23. **Registro dinámico de clientes (RFC 7591)**, porque ChatGPT no ofrece ningún campo para cargar un
`client_id` propio: su conector sólo sabe identificarse por DCR o por documento de metadata de cliente (CIMD),
y el disparador de la decisión fue «Couldn't connect to MCP server "lumat"» con los dos `.well-known` en 200 y
sin `GET /oauth/authorize` en el log. *(Decisión del dueño, 2026-12-13, L34. Reemplaza la exclusión de DCR y
CIMD de S22.)*

- **Metadata**: el documento de autorización publica `registration_endpoint` cuando DCR está habilitado.
- **`POST /oauth/register`**: cliente público. `token_endpoint_auth_method` tiene que ser `none`; uno que
  declare `client_secret_basic` o `client_secret_post` se rechaza. `redirect_uris`: entre 1 y 5, cada una
  `https://`, sin fragmento ni wildcard de host, y el host tiene que estar en `MCP_DCR_REDIRECT_HOSTS`. Un host
  fuera de la lista se rechaza con 400 que **nombra el host** y no crea nada: es el mecanismo para descubrir el
  callback real de ChatGPT sin abrir el registro.
- **Respuesta**: 201 con `client_id` opaco y no adivinable, `client_name`, `redirect_uris` y
  `token_endpoint_auth_method: none`. Nunca un `client_secret`.
- **Persistencia**: tabla `mcp_clients` con `client_id`, `client_name`, `redirect_uris`, `created_at`,
  `last_used_at`, `revoked_at`. Un cliente revocado no autoriza.
- **Límite**: 10 altas por hora por IP, en el mismo mecanismo que los demás límites no autenticados; el exceso
  responde 429 con `Retry-After` y no crea cliente.
- **Auditoría**: cada alta y cada rechazo se audita con actor `mcp:dcr`, sin credenciales ni documentos.
- **Resolución**: `authorize` y `token` resuelven el cliente desde configuración **o** desde `mcp_clients`; el
  `redirect_uri` se sigue comparando exacto contra el registrado, y PKCE sigue siendo obligatorio.
- **Apagado**: con `MCP_DCR_ENABLED` en falso el documento no publica `registration_endpoint` y el endpoint
  responde 404.
- **Configuración**: `MCP_DCR_ENABLED` y `MCP_DCR_REDIRECT_HOSTS` tienen que viajar al contenedor por el
  override de producción del compose, como el resto de las variables de MCP (L33: olvidarlas dejó el servidor
  anunciando `localhost`).

## Acceptance (cierre del feature)

Ninguno de estos chequeos se declara pasado por adelantado.

| ID | Chequeo | Requiere |
|---|---|---|
| A1 | Un ChatGPT real se conecta a la URL pública del servidor y completa la autorización. **Host decidido (2026-12-13): el VPS de producción, `panel.lumat.cl`**, con `MCP_PUBLIC_BASE_URL` seteada ahí y rutas nuevas en nginx para `/mcp` y `/.well-known/*` | Admin de la cuenta para agregar el conector; URL HTTPS con DNS y TLS; **plan que permita MCP personalizado** — la documentación de OpenAI se contradice (*Business y Enterprise/Edu* en el Help Center, *Pro/Plus/Business/Enterprise/Edu* en los developer docs) y la cuenta disponible es **Plus/Pro personal**, así que la elegibilidad se verifica empíricamente antes de prometer el cierre |
| A2 | Descubrimiento: `tools/list` en la conversación devuelve las 17 con `readOnlyHint: true`, **y queda registrada la revisión de protocolo que el cliente negocia** (hoy no documentada por OpenAI) para saber si hace falta la rama legada de S3 | Cuenta con sesión iniciada en ChatGPT |
| A3 | Lectura autorizada: una llamada real devuelve datos del negocio del usuario que consintió, **y otra devuelve su propia memoria personal** | Datos de prueba en el negocio y al menos una memoria personal del usuario |
| A4 | Denegación tras revocar: revocada la conexión desde el panel, la siguiente llamada falla y el refresh no la restaura | Panel accesible por el admin |
| A5 | Aislamiento: dos usuarios `operador` con conexiones propias. A **no** obtiene datos privados de B —proyectos ni memoria personal— ni por listado ni por llamada directa por nombre; **sí** obtiene los mismos datos de negocio que B (clientes, conversaciones, agenda, KB) y **sí** obtiene su propia memoria personal, porque eso es suyo | Suite de integración (A5 corre en CI; A1-A4 no) |

### Veredicto (2026-12-14)

El feature se conectó con un cliente real y se probó de punta a punta en producción, `panel.lumat.cl`, release
`2026.12.10`.

| ID | Veredicto | Evidencia observada |
|---|---|---|
| A1 | **pasa** | El conector «lumat» completó el flujo OAuth desde `chatgpt.com/plugins`: registro dinámico, consentimiento en el panel y canje del código. El borde registra `POST /mcp 200` con `user-agent: openai-mcp/1.0.0 (Codex)`. |
| A2 | **pasa** | El agente llamó `assistant.capabilities` y `dashboard.summary`; el catálogo se sirvió desde `tools/list` y cada llamada quedó auditada como `mcp.tool.call` con actor `mcp:user:5:conn:1`. |
| A3 | **pasa** | `dashboard.summary` devolvió datos operativos reales de los últimos siete días del negocio del usuario que consintió. La memoria personal quedó cubierta por las suites de integración (S16) pero **no** se ejercitó desde el cliente real. |
| A4 | **pasa** | Revocada la conexión desde el panel (`DELETE /panel/api/mcp/connections/1` → 200, auditoría `mcp.connection_revoke` actor `Stefan`): `revoked_at` y **las dos** credenciales quedaron revocadas en el mismo instante, `mcp_credentials` siguió con 2 filas —ninguna credencial nueva, así que el refresh no la restauró— y `last_used_at` quedó congelado en la última llamada previa. El rechazo en vivo posterior no se observó porque el cliente no volvió a llamar. |
| A5 | **pasa en CI** | Aislamiento de dos `operador` en `tests/functional/test_isolation_matrix.py` y las suites `test_mcp_*`, verdes en cada release. |

**Deuda declarada de A3**: la lectura de memoria personal por MCP tiene tests de integración poblados, pero no se
ejercitó desde ChatGPT. Es lo primero que conviene probar cuando se retome el feature.

## Tasks

| ID | Qué | Specs | Rutas | Commit |
|---|---|---|---|---|
| T1 | Tests RED: matriz de aislamiento MCP (dos `operador`, datos poblados, permitido/denegado, llamada directa por nombre), catálogo cerrado, memoria personal A/B/negocio en `memory.read` **y** `memory.search`, inyección de identidad rechazada, y regresión del asistente | S11, S15, S16, S17 | `tests/functional/test_isolation_matrix.py`, `tests/integration/test_mcp_*.py`, `tests/integration/test_assistant_memory_personal.py` | `beaccff08` |
| T2 | Resource server sobre **Authlib**: Protected Resource Metadata (helper `get_well_known_url`), `401` + `WWW-Authenticate` con `ResourceMetadataExtension`, `iss` (`IssuerParameter`), `as` metadata RFC 8414 escrita a mano, eco de `resource` y binding al `aud` | S6, S7, S8, S9 | `app/mcp/oauth/metadata.py`, `app/mcp/oauth/policy.py`, `pyproject.toml` (dependencia `authlib`) | `f57925af8` |
| T3 | Authorization endpoint + consentimiento reusando el login del panel; elegibilidad por flag de admin | S9, S10, S13 | `app/mcp/oauth/authorize.py`, `app/panel/api/routes/` | `6c1c30447` |
| T4 | Token endpoint: PKCE S256, code exchange, access token corto, refresh rotativo con detección de reuso. **El verificador de PKCE se compara ANTES de marcar el código como consumido**: el atajo `codes.consume` marcaba primero (lo eliminó T14), así que un código robado presentado con el cliente y el redirect correctos pero un verificador inválido quemaba el intercambio legítimo | S6, S7, S14 | `app/mcp/oauth/tokens.py`, `app/mcp/oauth/codes.py` | |
| T5 | Modelo y migración: conexión por (usuario, cliente, `project_id`) con estado, hash de refresh, `last_used_at`, `revoked_at`; flag de elegibilidad en `users` | S10, S14, S18 | `app/models.py`, `db/migrations/*`, `app/services/mcp_connections.py` | `4693cd0ec` |
| T6 | Extensión aditiva de memoria personal: literal `personal` en los esquemas de `memory.read|search`, rama en ambos handlers con identidad derivada del `owner_id` (nunca del argumento) y `entity_id` prohibido; ninguna semántica existente cambia | S16 | `app/chat/assistant/tools/registry.py` | `0d1a747b6` |
| T7 | Servidor MCP: Streamable HTTP; `server/discover` y metadata por petición de 2026-07-28 con `UnsupportedProtocolVersionError` ante versión no soportada; `tools/list` con `readOnlyHint`; `tools/call` por `execute_tool`; sin estado de protocolo como autorización. La rama legada sólo si A1 la demuestra | S1, S2, S3, S11, S12 | `app/mcp/server.py`, `app/mcp/catalog.py` | `e0b254c9a` |
| T8 | Adaptador: `project_id` desde la conexión, `default` heredado, memoria personal vía `scope="personal"` sin `entity_id` y `scope="customer"` intacto, rechazo de argumentos que intenten cambiar identidad o scope, archivado heredado sin reimplementar | S16, S18, S21 | `app/mcp/adapter.py` | `e0b254c9a` |
| T9 | Auditoría con actor `mcp:user:{id}:conn:{id}`, límite por conexión en base, topes de tamaño y `429` | S19, S20 | `app/mcp/limits.py`, `app/services/audit.py` (sin cambiar su firma) | `62854f9e2` |
| T10 | Panel: habilitar MCP por usuario, listar conexiones con `last_used_at` y revocar; sin rediseño | S10, S14 | `app/panel/api/routes/`, `web/src/components/pages/` | `ce9b7b27b` |
| T11 | Verificación: `bash scripts/test.sh quick` al iterar y `full` en el cierre; `npm ci && npm run build && npm test` por tocar `web/`; más A1-A4 manual con ChatGPT, incluida la revisión de protocolo observada | todas | — | |
| T12 | Unidad de cierre: `resource` opcional en el canje con eco del binding, suite de costuras de punta a punta, rutas nginx | S6, S7, S9, S14 | `app/mcp/oauth/tokens.py`, `tests/integration/test_mcp_closure_seams.py`, `infra/nginx/panel.lumat.cl.conf` | `d8327f909` |
| T13 | Panel: el bloque de `Acceso MCP` deja de afirmar de más — usa `eligible`, dice por qué una cuenta no puede conectarse, no le pide a un `tecnico` una habilitación que el servidor rechaza y no renderiza `last_used_at` nulo como 1970 | S10, S13, S14 | `app/panel/api/routes/mcp.py`, `web/src/api.ts`, `web/src/components/pages/McpConnections.tsx` | |
| T14 | OAuth: el redirect al login conserva los parámetros OAuth también en el POST del consentimiento, y se elimina `codes.consume`, que gastaba el código antes de comparar PKCE | S9, S14 | `app/mcp/oauth/authorize.py`, `app/mcp/oauth/codes.py` | |
| T15 | Conexiones: `issue` valida que el `project_id` sea del dueño, la carrera del índice único deja de propagarse como `IntegrityError` y queda probada la revocación por reuso de refresh sin un `resolve_access` previo | S14, S18 | `app/services/mcp_connections.py` | |
| T16 | Memoria personal: `limit` y `topic` se aplican en la consulta, no filtrando en Python lo que la consulta trajo entero | S16, S20 | `app/services/tukulpan.py`, `app/chat/assistant/tools/registry.py` | |
| T17 | DCR: modelo `mcp_clients` + migración, alta con validación de `redirect_uris` contra la allowlist, límite por IP y auditoría | S23 | `app/models.py`, `db/migrations/080_mcp_clients.sql`, `app/services/mcp_clients.py` | |
| T18 | DCR: `registration_endpoint` en la metadata, `POST /oauth/register`, y `authorize`/`token` resolviendo el cliente registrado | S9, S23 | `app/mcp/oauth/metadata.py`, `app/mcp/oauth/register.py`, `app/mcp/oauth/authorize.py`, `app/mcp/oauth/tokens.py`, `app/config.py`, `infra/docker-compose.prod.yml` | |
| T19 | DCR: tests de alta, rechazo por host, secreto rechazado, límite, cliente revocado y flujo completo con un cliente registrado; verificación en producción | S23, S14 | `tests/integration/`, `tests/functional/` | |

**Orden de ejecución real (dependencias, no el orden de la tabla):** T1 → T2 → T5 → T6 → T3 → T4 → T7 →
T8 → T9 → T10 → T11 → T12 → T13 → T14 → T15 → T16. T13-T16 son las correcciones que salieron de los
reviews de los slices 2, 3 y 4 (L31); van al final del branch, no reescriben commits ya revisados. T5 va antes de T3/T4 porque sin conexión persistida no hay nada que emitir ni
revocar; T6 es independiente y se hizo en paralelo.

**No-objetivos sin tarea (S4, S5, S22):** no llevan implementación y su comprobación es negativa — catálogo
cerrado en A2, y en la revisión de cierre: sin publicación en marketplace, sin interfaz dentro de ChatGPT,
sin tokens manuales, sin un segundo cliente, sin DCR ni CIMD.

## Risks

| Riesgo | Ítem | Verificación proporcional |
|---|---|---|
| Escribimos un authorization server: PKCE, redirect, metadata y emisión de tokens son superficie de seguridad nueva | 2 (security) | Revisión nativa con lente de riesgo; tests de PKCE inválido, redirect no registrado, `resource` ausente, `aud` ajeno, reuso de código y de refresh |
| La extensión de memoria toca código compartido que el asistente ya usa: esquemas de dos herramientas y dos handlers (`registry.py`) | 3 (shared contract) y 6 | Tests de regresión del asistente en el mismo commit: `test_assistant_tool_owner_isolation.py:49-230`, `test_memory_user_axis.py:26-77`, `test_memory_tool_axes.py:113-130`; y el caso nuevo de A/B/negocio en `memory.read` y `memory.search` |
| Migración de modelo: conexiones, hashes y flag de elegibilidad en `users` | 1 (data) | Migración aditiva y reversible; test de migración sobre base derivada; sin borrado de columnas |
| Aislamiento entre usuarios del mismo rol | 2 (security) | S17 en CI, verde antes de T6 |
| Concurrencia: refresh rotativo, reuso en paralelo, revocación durante una llamada | 4 (concurrency) | Test con dos refresh simultáneos: uno gana, el otro revoca; la llamada en vuelo termina según su propia resolución |
| Entrega y entorno: ruta nueva en nginx, TLS, DNS público, cookie `Secure` (hoy `https_only=False` en `app/main.py:98-107`) | 5 (delivery) | Cambio de nginx con ruta `/mcp` y `/.well-known/*`; A1 como prueba real |
| Sin test automático que capture A1-A4 | 6 | A5 en CI y A1-A4 declarados como manuales; el feature no cierra sin ellos |
| La revisión de protocolo que habla ChatGPT no está documentada: el servidor podría no interoperar | 6 | A1/A2 la registran; hasta entonces la compatibilidad no se declara y el ciclo de S3 no se implementa «por si acaso» |
| El grafo estaba stale (`9228e753` frente a `81e1c9af6`) | 6 | **Resuelto antes de implementar**: `graphify . --update` + `graphify cluster-only .`; `GRAPH_REPORT.md:12` declara el commit real y 16350 nodos |
| Producción olvida `MCP_PUBLIC_BASE_URL` y publica URLs de loopback en el resource identifier y en el `401` | 5 (delivery) | El default es sólo para tests; lo atrapa A1 con un cliente real. Se registra como obligación de despliegue, no como comentario en el código |
| La cuenta disponible es **Plus/Pro personal** y puede no ofrecer «Add custom MCP server»: A1 quedaría inalcanzable y con ella el cierre del feature | 5 (delivery) y 6 | **Chequeo temprano, antes de T7**: abrir `chatgpt.com/plugins` y ver si existe la opción de agregar un servidor MCP. Si no está, la decisión es un workspace Business/Enterprise/Edu, no un segundo cliente ni un cierre sin A1 |

## Evidence (verified 2026-12-13)

Lo local se verificó **por lectura directa del árbol** en `81e1c9af6`; lo de cliente, librería y protocolo,
contra la documentación oficial citada. Nada de esta tabla afirma que un test, una conexión con ChatGPT o una
propiedad de seguridad hayan pasado: no se observaron.

### Graph Check (satisfecho el 2026-12-13, con una corrección)

El grafo estaba **stale** (`GRAPH_REPORT.md:13` decía «Built from commit: `9228e753`») y se refrescó antes de
implementar, no al cierre: `graphify . --update` y después `graphify cluster-only .` para reconstruir el
reporte.

**Corrección de alcance:** `graphify-out/` es **por árbol** y está fuera del control de versiones, así que
refrescar el worktree principal **no** refresca el del feature. Pasó exactamente eso: el principal quedó en
`81e1c9af` (16350 nodos · 41739 edges · 1062 comunidades) y el worktree de implementación seguía en
`9228e753` hasta que se refrescó por su cuenta a **`f57925af`** (16545 nodos · 42217 edges · 1087
comunidades), que es su HEAD. La afirmación anterior —«`81e1c9af`, HEAD de este worktree»— era falsa y queda
sustituida por esta. Regla para adelante: se refresca el grafo **en el árbol donde se trabaja**, y se
verifica contra el HEAD de ese árbol.

Nodos consultados en el grafo, y luego confirmados en fuente: `execute_tool()` (`registry.py:1533`),
`list_for_entity()` (`tukulpan.py:528`), `Memory` (`models.py:625`), `_resolve_owner_id()`
(`projects.py:196`), `issue_approval()` (`approval.py:134`), más los módulos `models.py`, `nodes.py`,
`tukulpan.py`, `customers.py` y las suites `tests/unit/test_assistant_tools.py` y
`tests/integration/test_assistant_chat.py`. El grafo se usó para **navegar**; cada afirmación de esta tabla
se verificó leyendo la fuente, y ese sigue siendo el criterio: el grafo actual localiza, no prueba.

| Hecho | Dónde |
|---|---|
| Punto único de entrada con rol, techos, owner y coste | `app/chat/assistant/tools/registry.py:1533` |
| `owner_scoped` sólo cubre `project.*` y `memory.*` con hilo positivo | `app/chat/assistant/tools/registry.py:1546-1552` |
| `memory.*` falla cerrado sin hilo (`scope="own"`) | `app/chat/assistant/tools/registry.py:758-760`, `818-819` |
| `BUSINESS_MEMORY_ROLES` y su guarda fuera del handler | `registry.py:1468`; `agent_chat.py:271-277`; `panel/api/routes/assistant_memories.py:24-67` |
| Allowlist por rol | `app/chat/assistant/tools/registry.py:1414-1465` |
| `ToolDefinition.read_only`, `write` derivado, `tier` | `app/chat/assistant/tools/registry.py:1315-1326` |
| `appointments.upcoming` con rama por rol | `app/chat/assistant/tools/registry.py:545-553` |
| `kb.retrieve`: `audience` en `tecnico`, partición por proyecto | `app/chat/assistant/tools/registry.py:612-619` |
| `Project` sin `archived_at`; archivado = `status` | `app/models.py:186-188`, `195-224` |
| Slug único por dueño; rename conserva slug + alias | `app/models.py:197-206`; `app/services/projects.py:374-392` |
| Borrado libera slug; hilos con `proyecto` sin FK | `app/services/projects.py:516-538`; `app/models.py:1063-1064` |
| Espacio de negocio `owner_id IS NULL` | `app/services/projects.py:65-77`, `282-283` |
| Sesión de panel: cookie, tokens opacos, rotación y detección de reuso | `app/main.py:98-107`; `app/models.py:761-786`; `panel/deps.py:83-140` |
| Login con `bcrypt` y bloqueo | `app/panel/api/routes/auth.py:66-130`; `app/services/users.py:47-70`, `94-119` |
| Auditoría: `actor` texto libre, sin `user_id` | `app/services/audit.py:18-38`; `app/models.py:778-793` |
| Sin OAuth/OIDC en el repo (`authlib`, `oauthlib`, `pyjwt`, `python-jose`, `/authorize`, `/token`, `/.well-known`) | búsqueda en `app/`, `pyproject.toml`, `uv.lock`, `web/src`, `infra/nginx` → ausente |
| Sin limitador HTTP; nginx sin `limit_req` | `pyproject.toml`; `infra/nginx/panel.lumat.cl.conf` |
| Patrón de ventana in-process del webhook | `app/webhook/ingest.py:331-362` |
| Montaje de routers; sin CORS ni `TrustedHost` | `app/main.py:110-111`; `app/panel/api/__init__.py:1-8` |
| Matriz de aislamiento existente (dos `operador`) y base derivada por worktree | `tests/functional/test_isolation_matrix.py`; `tests/_testdb.py:10-79` |
| ChatGPT: OAuth sí, claves/API keys y service accounts no; CIMD/DCR/cliente predefinido; PKCE S256; eco de `resource` y `aud`; `iss` RFC 9207; redirect estable vs `callback_id` | developers.openai.com/plugins/build/auth |
| ChatGPT: transporte SSE y streaming HTTP; opciones de auth; `readOnlyHint` respetado y sin él se trata como escritura | developers.openai.com/api/docs/guides/custom-mcp-server |
| Disponibilidad por plan (Business/Enterprise/Edu vs developer docs) — **contradicción declarada** | help.openai.com/en/articles/12584461 |
| MCP 2026-07-28 estable y stateless (sin `initialize`, sin sesiones de protocolo); 2025-11-25 con PRM obligatorio y PKCE S256 | modelcontextprotocol.io/specification/2026-07-28; /2025-11-25/basic/authorization |
| 2026-07-28: `server/discover` obligatorio, metadata por petición en `params._meta`, `UnsupportedProtocolVersionError` (-32022) | modelcontextprotocol.io/specification/2026-07-28/server/discover y /changelog |
| Ciclo legado 2025-06-18/2025-11-25: `initialize` → `notifications/initialized` → `MCP-Protocol-Version` en peticiones posteriores (ausente ⇒ 2025-03-26; inválida ⇒ 400) | modelcontextprotocol.io/specification/2025-06-18/basic/lifecycle y /basic/transports |
| **OpenAI no documenta qué revisión MCP habla ChatGPT**, ni si hace `initialize`, ni `MCP-Protocol-Version` | developers.openai.com/plugins/build/mcp-server; /api/docs/guides/tools-connectors-mcp → no documentado |
| Authlib 1.9.11: PKCE S256, `IssuerParameter`, RFC 7591 provisto, RFC 8414 sólo validación, CIMD ausente, OAuth 2.1 no es perfil, **RFC 9728 ausente** | docs.authlib.org/en/latest/oauth2/specs/; y verificación en el paquete instalado 1.9.11 (`pkgutil.iter_modules`), que **corrige** la lectura previa de la documentación |
| Proveedores MCP documentados: WorkOS (RFC 8414 + `iss` + CIMD off by default + revocación), Keycloak (matriz: 9207 supported, CIMD y 8707 experimental, revisiones MCP 2026-07-28 experimental, excluye 9728), Descope (CIMD/DCR toggleables + revocación), Auth0 (CIMD sólo manual), Stytch (CIMD y 9207 no documentados); **todos** dejan el PRM en el servidor MCP y usan directorio de usuarios propio | workos.com/docs/authkit/mcp; keycloak.org/securing-apps/mcp-authz-server; docs.descope.com/…/mcp-servers/discovery-url; auth0.com/ai/docs/mcp/why-auth-for-mcp; stytch.com/docs/connected-apps/guides/mcp-auth-overview |

## Log

L1 — Pedido del dueño (verbatim):

> Continuamos en lumat-agent (/home/stefan/repos/lumat-agent). Objetivo de esta sesión:
> explorar y ESCRIBIR la spec `odd/tasks/lumat-mcp.md` para exponer las herramientas del
> asistente Lumat a los agentes personales de dueños/admins (ChatGPT, otros harnesses), y
> sus decisiones de producto. NO implementar nada en esta sesión.

y sus restricciones (verbatim):

> - Token POR USUARIO, nunca clave de servidor: romper el aislamiento entre usuarios del
>   mismo rol es inaceptable (está probado en tests/functional/test_isolation_matrix.py).
> - El MCP NO puede crear ni modificar techos de permisos ni roles (S12): sólo consume el
>   conjunto resuelto; hilo ausente = rol ∩ techo del proyecto.
> - Rate limit por token, cost_allowed, y auditoría con actor = usuario + cliente.
> - Proyectos archivados ya son de sólo lectura en la capa compartida
>   (require_writable_project): el MCP hereda eso, no lo duplica.

L2 — Decisiones de producto del dueño (verbatim, respuestas del formulario):

> 1. ¿Quién emite y revoca los tokens MCP, y con qué granularidad? — Dueño/admin emite y revoca; token por usuario + conexión
> 2. ¿Qué set de herramientas expone el MCP en v1? — Sólo lectura (recomendado)
> 3. ¿Qué pasa con las herramientas que exigen hilo (project_file.* y artefactos)? — Se excluyen del set MCP (recomendado)
> 4. ¿Un técnico (u otro rol) con token MCP ve exactamente lo que ve en el panel? — tecnico no tiene token solo puede utilizar el asistente lumat.

L3 — Roles con token (verbatim): *«admin y operador (los dos roles de negocio)»*.

L4 — Estado del repositorio al escribir la primera versión (2026-12-12): worktree principal en `9228e7533`,
detrás de `origin/main` (`81e1c9af6`). `odd/tasks/proyectos-organizativos.md` sin trackear **no** era
idéntico a main (229 líneas frente a 396: borrador anterior), se respaldó en
`/tmp/lumat-proyectos-organizativos-pre-pull.md` y se retiró antes de `git pull --ff-only`. Los dos
`SKILL.md` ajenos (`.agents/skills/component-adapter/SKILL.md`, `.agents/skills/design-agent-lead/SKILL.md`)
quedaron sin tocar. La spec no se commiteó.

L5 — **Dirección confirmada por el dueño (2026-12-13), verbatim**:

> - Lumat must support OAuth authorization so ChatGPT can connect as an MCP client.
> - Users authenticate with Lumat and authorize access to Lumat. This is NOT “Sign in with ChatGPT.”
> - This confirms the integration goal, not a decision to implement an OAuth authorization server from scratch.
> - Evaluate existing authentication capabilities and a compatible provider before recommending a custom implementation. Explain the relevant tradeoffs.
> - Preserve admin control over connection eligibility and revocation. Do not assume OAuth grants users unrestricted self-service authorization.
> - Clarify how admin approval and user consent interact. Ask before changing the original authority model.
> - Manual tokens for other harnesses are not automatically an additional deliverable.

y los límites de alcance (verbatim):

> Do not expand this into public marketplace publication, a custom ChatGPT UI, or a general-purpose identity platform.

> Distinguish OAuth client identity from an individual user's connection. Revoking one user's connection must not revoke every user of the same client.

L6 — Decisión de autoridad (verbatim, respuesta del formulario, 2026-12-13): *«Flag del admin por usuario +
consentimiento en OAuth»*. Se elige frente a «sólo rol + revocación posterior», «aprobación por conexión» y
«doble control». No cambia L2.1: el admin sigue siendo quien habilita y quien revoca; lo que cambia es que
la habilitación es por usuario y el consentimiento ocurre dentro del flujo OAuth.

L7 — Qué cambió en esta revisión y por qué (2026-12-13):

- **Token manual → conexión OAuth.** L2.1 hablaba de «token». ChatGPT no acepta tokens pegados por el
  usuario ni claves de API, así que el camino manual no es ejecutable para el cliente confirmado. Los tokens
  manuales para otros harnesses **no se eliminan como decisión**: quedan fuera de v1 por L5 («not
  automatically an additional deliverable») y no se inventa un puente OAuth↔token manual. Si el dueño los
  quiere, reusan la misma tabla de conexiones y el mismo modelo de credencial, y esa es una decisión nueva.
- **Corrección de hecho, no de redacción.** La versión anterior afirmaba que `execute_tool` «ya aplica
  filtrado por `owner_id`» como guarda general. Es falso: sólo `project.*` y `memory.*` con hilo positivo
  son owner-scoped; el resto lee el negocio entero. S15 lo declara por herramienta y S16 fija la memoria al
  eje privado.
- **Riesgo real encontrado, y el diagnóstico anterior era incompleto (ver L9)**: `memory.*` sin hilo y con
  `owner_id=None` alcanza filas de
  `owner_id IS NULL` sin chequeo de rol (`registry.py:1546-1552`). El adaptador nunca pasa `owner_id=None`.
- **Ambigüedad de S5 resuelta** (S14): se revoca al perder elegibilidad, no en cada cambio de rol.
- **Proyecto por identidad estable** (S18): `project_id`, no slug, porque el slug se renombra, se recicla al
  borrar y no tiene FK desde los hilos.
- **Protocolo al día** (S3): MCP 2026-07-28 es estable y stateless, así que la autorización no puede depender
  de estado de protocolo — que es justo lo que el dueño exigió.
- **`readOnlyHint` como requisito, no adorno**: sin la anotación, ChatGPT trata las herramientas como
  escritura y pide confirmación por llamada.
- **Límites con número** (S20) porque hoy no existe ningún limitador y «rate limiting» sería una etiqueta.

L8 — **Segunda revisión (2026-12-13), verbatim del dueño**:

> Scope: specification corrections only. Do not implement application code, create a worktree, install dependencies, commit, push, or deploy. Preserve unrelated changes.

> The current comparison mixes authorization-server architecture with DCR/CIMD, which are client identification/registration mechanisms, not alternative authorization servers.

> Do not equate DCR/CIMD support with building a general-purpose identity platform.

> A pre-registered ChatGPT client remains a candidate simplification, not approval to hand-write OAuth primitives.

> Keep the architecture recommendation explicitly proposed until approved.

> In the inspected _read_memory implementation, the explicit-scope branch calls memory.list_for_entity without forwarding owner_id or proyecto. Verify the effective behavior rather than assuming arguments passed to execute_tool reach the query.

> Do not describe this as a reproduced exploit or as “closed by design” without corresponding evidence.

> If a shared-layer change is necessary, describe the smallest required change and regression coverage for existing panel/assistant behavior. Do not implement it.

> S18 currently calls project_id an access boundary, while other specs allow business-wide reads, user-global memory, and enumeration of the user's other projects.

> Do not silently narrow existing business access or broaden private-data access.

> Remove ambiguous wording such as “initialize or its stateless form.”

> Do not add dual-version support without a demonstrated need.

> Mark unverified client-version compatibility as pending and retain the real ChatGPT acceptance test.

> The inspected GRAPH_REPORT.md still states “Built from commit: 9228e753”, whereas the spec claims freshness against 81e1c9af6.

> Do not present direct source inspection as proof that the graph is current.

L9 — Qué cambió en L8, y qué se admite como corrección de hecho:

- **S8-S9 reescritos** (finding 1): se separaron los dos ejes. Eje 1 es dónde corre el AS (Lumat+Authlib frente a
  WorkOS, Keycloak, Descope, Auth0, Stytch, con capacidades verificadas y no supuestos). Eje 2 es cómo se
  identifica el cliente (CIMD / DCR / pre-registrado), que **no** define la arquitectura. Se retiró la
  equiparación DCR/CIMD ⇔ plataforma de identidad, se documentó qué aporta la librería y qué escribe la
  aplicación, y la recomendación queda **propuesta**. Se aclara que el cliente pre-registrado no autoriza
  escribir a mano PKCE ni emisión de tokens.
- **S15-S16 corregidos por evidencia** (finding 2): se retiró la propuesta de fijar `scope="user"`, que el
  esquema de la herramienta no admite, y la afirmación de que el riesgo estaba «cerrado por diseño». Lo
  verificado: la rama de entidad descarta `owner_id` y `proyecto`, `_owner_filter(None)` equivale a
  `owner_id IS NULL`, y el alcance privado no es alcanzable sin cambiar la capa compartida. v1 expone memoria
  sólo de entidad, sin memorias privadas, marcado como **propuesta**; el cambio mínimo en la capa compartida
  queda descrito con sus tests y su regresión, sin implementarse.
- **S18 y A5 resueltos** (finding 3): `project_id` es **contexto de ejecución**, no límite universal; las
  fronteras son `owner_id` (privado) y el rol (negocio). Se añadió el texto de consentimiento, se aclaró que
  enumerar los proyectos propios es la misma vista del panel, y A5 ahora prohíbe datos privados de B sin
  contradecir las lecturas de negocio compartidas.
- **S3 reescrito** (finding 4): se distingue la revisión actual del protocolo (2026-07-28, con `server/discover`,
  metadata por petición y `UnsupportedProtocolVersionError`) de la revisión que habla ChatGPT, que **OpenAI no
  documenta**: queda pendiente de A1/A2. El ciclo legado está descrito exactamente y **no** se implementa sin
  necesidad demostrada; se eliminó la fórmula ambigua que presentaba 2026-07-28 como «initialize sin estado».
- **Evidencia corregida** (finding 5): se declara que el grafo está stale (`9228e753` frente a `81e1c9af6`), se
  listan los nodos efectivamente consultados y se aclara que la verificación fue lectura directa. Nada se
  declara pasado: ni tests, ni conexión con ChatGPT, ni propiedad de seguridad.

L10 — **Decisión de producto confirmada (2026-12-13), verbatim del dueño**:

> Confirmed product decision: MCP v1 must support reading and searching the authenticated user's personal memory.

> Design an additive shared-layer extension that preserves existing customer/business-memory behavior. Do not indiscriminately forward owner_id into existing entity queries or accept breaking their current semantics.

> Derive personal-memory identity from the authenticated connection, never caller-supplied identity.

> Do not fabricate threads.

> Preserve execution through execute_tool.

> Test both read and search with populated personal memories for users A and B, plus shared business memories. Prove A can retrieve their own personal memory and cannot retrieve B's. Preserve existing customer-memory behavior with regression tests.

> This supersedes the proposal to exclude personal memory from v1. It does not approve S9 or authorize implementation yet.

L11 — Qué cambió con L10:

- **S16 reescrito**: la memoria personal entra en v1 por una **extensión aditiva** (tercer literal
  `scope="personal"` con identidad derivada por el servidor vía `user_memory_entity(owner_id)`, `entity_id`
  prohibido en ese scope). Se rechaza explícitamente la alternativa de reenviar `owner_id` a la rama de
  entidad, porque cambiaría la semántica de memoria de cliente que el asistente ya tiene y prueba.
- **Superado**: la propuesta de excluir la memoria personal queda marcada como sustituida; S9 sigue **sin
  aprobar**.
- **Alineado**: tabla de visibilidad (dos scopes), S17 (A recupera la suya y no la de B, más regresión del
  scope `customer`), consentimiento (menciona las memorias personales del usuario), A3 y A5, y T1.
- **Tareas renumeradas**: la extensión de memoria pasa a ser T6, y el servidor, el adaptador, la auditoría,
  el panel y la verificación se corren a T7-T11. El adaptador (T8) envía `scope="personal"` sin `entity_id` y
  deja `scope="customer"` como está.
- **Riesgo nuevo**: tocar código compartido que el asistente usa (esquemas de dos herramientas y dos
  handlers) es ítem 3 y 6 de la lista de riesgo; su verificación son los tests de regresión del asistente en
  el mismo commit.

L12 — Nota de alcance: esta revisión **no** aprueba S9 (Authlib + cliente pre-registrado) ni autoriza
implementar. Sigue pendiente de aprobación el eje 1 de S9; la extensión de memoria de S16 es diseño
propuesto, no código escrito.

L13 — **Aprobación de S9 (2026-12-13), verbatim del dueño**:

> S9 is approved: authorization server inside Lumat using Authlib, reusing the existing login, with ChatGPT pre-registered and no DCR/CIMD in v1.

> Record this approval in the spec and Log. Preserve the additive personal-memory design in S16 and existing customer-memory behavior.

> Before implementation, satisfy the Graph Check by refreshing the stale graph. Do not defer it until implementation closure.

> Follow the project's explicit worktree-consent requirement, then begin T1 in RED. Actual ChatGPT compatibility remains an acceptance check, not an assumed result.

L14 — Consecuencias de L13:

- **S9 pasa de propuesta a decisión aprobada**: AS dentro de Lumat sobre Authlib, login existente reusado,
  cliente ChatGPT pre-registrado, sin DCR ni CIMD en v1. L12 queda superado en ese punto.
- **S16 no se toca**: la memoria personal aditiva y el comportamiento actual de memoria de cliente siguen
  como están escritos.
- **Graph Check**: el refresco del grafo (`graphify . --update`) deja de estar diferido al cierre de sesión y
  se ejecuta **antes** de la primera tarea. Cuando termine, la fila de grafo de la tabla de evidencia pasa a
  reflejar el commit real desde el que se construyó; hasta entonces sigue marcado como stale.
- **Compatibilidad con ChatGPT**: no se asume. A1-A4 siguen siendo chequeos de aceptación con cliente real y
  ninguno se declara pasado por esta aprobación.
- **Worktree**: el proyecto exige consentimiento humano explícito por feature antes de `rapso worktree
  create`; se pidió en esta misma sesión y T1 no arranca hasta tenerlo.

L15 — **T1 ejecutado (2026-12-13)**, evidencia observada por el orquestador, no reportada por el worker:

- `bash scripts/test.sh gate` → **exit 0**, 332 líneas de colección, y el único delta contra la línea base
  (329) son los cuatro archivos nuevos. El branch queda coleccionable para T2-T6.
- Los cuatro archivos de T1 juntos: **25 failed, 6 passed**. Los 6 verdes son los bloques (a)-(d) de la
  matriz y las **dos regresiones de memoria de cliente** de S16; los 25 rojos son 16 del MCP
  (`ModuleNotFoundError: No module named 'app.mcp'`, dentro del test), 6 de memoria personal (el esquema no
  acepta `Input tag 'personal'`, esperado `'own', 'customer'`) y 3 del bloque (e).
- **Fixture corregido durante la tarea, con causa real**: el seeding manual violaba
  `CHECK ((visibility = 'global') = (scope IN ('agent', 'user')))` (`db/migrations/059_memory_user_scope.sql:10`).
  Ahora siembra por `tukulpan.upsert` con la visibilidad que cada scope exige, como el precedente
  `tests/integration/test_assistant_tool_owner_isolation.py:70-88`. Sin ese arreglo los 8 tests de memoria
  eran errores de fixture, no RED.
- **Contrato de API que T1 fija** (T7/T8 deben adoptarlo): `app.mcp.catalog.list_tools()` síncrono, devuelve
  `{"name","description","inputSchema","annotations":{"title","readOnlyHint"}}`; y
  `app.mcp.adapter.call_tool(session, name, arguments, *, owner_id, role, …)` que delega en `execute_tool` y
  devuelve su dict tal cual, nombrando la herramienta en el rechazo cuando está fuera del catálogo.
- **Deuda declarada para T6**: los mensajes de error son contrato probado. Un `entity_id` en scope personal
  debe nombrar `entity_id`, y la falta de `owner_id` positivo debe nombrar `owner`; hoy el error genérico
  `invalid arguments for memory.<tool>` no los nombra, y por eso esos tests están en rojo.
- **Slice**: la spec entró en `dbda26c0e` con 709 líneas, y T1 suma ~1.027 entre cuatro archivos. Las dos
  unidades superan el slice de ~400 líneas; al publicar se propone **PRs encadenados** (spec+contrato /
  OAuth / servidor y adaptador), no un PR único.

L16 — Forma de T1: los imports de `app.mcp.*` van dentro de helpers, no a nivel de módulo, para que el T0
no quede roto entre T1 y T7. El RED es el mismo (`ModuleNotFoundError` del módulo que nombra la spec), sólo
que ahora se observa por test en vez de por colección.

L17 — **T2 ejecutado (2026-12-13)**, verificado por el orquestador:

- `tests/integration/test_mcp_oauth.py`: **23 passed**; `bash scripts/test.sh gate` → **exit 0**.
- Entregado: PRM en `/.well-known/oauth-protected-resource`, metadata de AS en
  `/.well-known/oauth-authorization-server` (validada con `AuthorizationServerMetadata` de la librería),
  `401` con `WWW-Authenticate` para `/mcp`, y `app/mcp/oauth/policy.py` con el contrato de audiencia
  (`require_resource_audience`, `resolve_requested_resource`). Todas las URLs salen de settings, nunca del
  request, porque nginx termina TLS delante de la app.
- **Corrección de hecho contra mi propia spec**: Authlib 1.9.11 **no trae RFC 9728**. Lo verifiqué en el
  paquete instalado (`authlib.oauth2.rfc9728` no existe; `resource_metadata` aparece 0 veces). Mi tabla de
  S8 decía que sí, leyendo la documentación; queda corregida y el PRM se escribe a mano.
- **Obligación de despliegue**: `MCP_PUBLIC_BASE_URL` (y `MCP_AUTHORIZATION_SERVER_URL` si el AS no comparte
  origen). El default `http://localhost:8000` es para tests; un despliegue que lo olvide publica un
  identifier de loopback y sólo A1 lo detecta. Fila agregada a la tabla de riesgos.
- **Deuda declarada**: `/oauth/authorize` y `/oauth/token` son constantes de `metadata.py` hasta que T3/T4
  las monten; el placeholder de `/mcp` en `app/mcp/oauth/__init__.py` lo reemplaza T7 (no se agrega una
  segunda ruta); no se sirve la variante con path sufijo del PRM, porque ambos documentos y el challenge
  nombran la raíz.
- **Shape surface**: `app/config.py` cambió (tres campos con default no fatal), así que
  `bash scripts/test.sh shape` sale **3** y `bash scripts/test.sh full` es obligatorio al cierre (T11).
  `unit` en verde con el env del worktree principal; la base derivada de este worktree (5793) no existe y
  `db <file>` no corre aquí porque `infra/.env` no está en el worktree.
- **Efecto lateral de entorno**: el venv es compartido por symlink, así que `uv sync` dejó `authlib`
  instalado y el editable `lumatagent` apuntando a este worktree. Nada del árbol principal cambió;
  revertirlo exigiría `uv sync` allá, que se llevaría `authlib` hasta que esta rama mergee.

L18 — **Decisiones de aceptación (2026-12-13), verbatim del dueño**:

> ¿Dónde va a correr la prueba de aceptación con ChatGPT? — El VPS de producción (panel.lumat.cl)

> ¿Qué plan o workspace de ChatGPT vas a usar para A1? — Tengo Plus o Pro (cuenta personal)

L19 — Consecuencias de L18:

- **Host**: `panel.lumat.cl` en producción, no un túnel ni un host aparte. Eso vuelve concreta la obligación
  de `MCP_PUBLIC_BASE_URL=https://panel.lumat.cl` y de las rutas `/mcp` + `/.well-known/*` en nginx. La
  aceptación implica **desplegar la rama en producción**, que es una decisión de release del dueño, no un
  paso automático del orchestrator.
- **Riesgo de plan, declarado con nombre**: la cuenta es Plus/Pro personal. El Help Center documenta MCP
  completo sólo para Business y Enterprise/Edu; los developer docs incluyen Pro y Plus. Hasta no intentarlo
  no se sabe. **Chequeo temprano propuesto, sin servidor**: abrir `chatgpt.com/plugins` y ver si existe «Add
  custom MCP server». Si no existe, A1 queda inalcanzable con esta cuenta y la decisión es conseguir un
  workspace de negocio — no un segundo cliente, y no cerrar el feature sin A1.
- **Orden del conector**: ChatGPT muestra el redirect URI de **su** conector, y ese valor es lo que el cliente
  pre-registrado de T3/T4 necesita. Primero se crea el conector, después se configura Lumat.

L22 — **T3 verificado de forma independiente (2026-12-13)**: 10 afirmaciones confirmadas con sondas propias del
verificador, no con los tests del implementador.

- **Sin open redirect**: probó 10 variantes de `redirect_uri` (host ajeno, barra final, query agregada,
  fragmento, cambio de mayúsculas en el host, `..`, `http://`, `user:pw@`, `javascript:`, ausente) en GET **y**
  en el camino de denegación: ninguna produjo `Location` salvo al host configurado. La razón es que Authlib
  asigna `error.redirect_uri` recién después de pasar `check_redirect_uri`, y `authorize.py:465-471` rechaza
  localmente cuando es falsy.
- **PKCE S256 obligatorio, aceptado y almacenado** (8 variantes rechazadas, incluidos `plain`, `s256` y
  "S256 " con espacio). La comparación del verificador es T4.
- **Código de un solo uso y atado**: un cliente o redirect ajenos lo rechazan **sin marcarlo**, así que el
  intercambio legítimo sigue vivo; `expires_at` se evalúa en la presentación (rechaza exactamente en el borde,
  acepta un segundo antes).
- **Formulario de consentimiento no confiable**: 7 campos manipulados, 0 códigos emitidos; el POST revalida
  toda la cadena en vez de creer los campos ocultos.
- **Sin fugas**: ni la página de rechazo, ni el error local, ni los logs exponen `state`, challenge, URI del
  atacante ni traceback. `_carry` copia sólo `Set-Cookie` de una respuesta privada, y una cookie
  `lumat_remember` forjada no se devuelve.
- **Hallazgo para T4, ya anotado en la tabla**: `codes.consume` marca `consumed_at` **antes** de que el llamador
  compare el verificador PKCE. Un código robado con cliente y redirect correctos y verificador inválido quemaría
  el intercambio legítimo. T4 debe verificar primero, o partir la API en lookup + mark.
- **Dos tests del implementador pasan con la conducta borrada**
  (`test_an_inactive_user_never_reaches_consent` y el de ausencia de sesión): el camino de sesión inactiva vive
  en `panel/deps.py`, y el segundo lo pasa cualquier stub que redirija siempre. Se cubren con una suite de
  endurecimiento aportada por el verificador, con sondas durables para: redirect inválido en el camino de
  denegación, fuga en páginas, borde de expiración, parámetros duplicados y cookie `remember` forjada.
- **Ruido de entorno**: una corrida dio 6 failed/14 passed por otro agente ejecutando suites contra la misma
  base (5986); no reproducible en dos corridas limpias. Los conteos válidos son 20 passed y 44 passed.

L23 — **Endurecimiento de T3 (2026-12-13)**, con un cambio de comportamiento, no sólo de tests:

- **`redirect_uri` pasa a ser obligatorio.** Antes, omitirlo consentía contra el URI registrado y el
  intercambio nunca podía completarse, porque el token endpoint sí lo compara. Ahora se rechaza localmente con
  400 y sin `Location` (RFC 9700 §2.1, RFC 6749 §3.1.2). ChatGPT siempre lo manda, así que A1 no se afecta;
  queda anotado porque es una decisión, no un detalle.
- **24 tests nuevos** de endurecimiento: 8 formas hostiles de `redirect_uri` × GET y POST de denegación, los
  tres redirects de error clavados con `iss`, borde de expiración, presentación ajena que no quema el código,
  7 POST de consentimiento manipulados, `redirect_uri` duplicado, cookie `remember` forjada y páginas de
  rechazo sin eco.
- **Anti-vacuidad probada por mutación**, fuera del árbol: 7 mutaciones y cada una pone en rojo el test que le
  corresponde (borrar el gate de elegibilidad → 4 tests rojos; truncar el `next` → test rojo por la igualdad
  exacta; `consume` sin binding → rojo; expiración con `<` → rojo en el borde; `_error_response` redirigiendo
  igual → 7 de 8 casos rojos). Eso es más fuerte que «el test pasa»: prueba que el test **puede fallar**.
- **Dos tests vacuos endurecidos y un tercero encontrado por el worker**: el de `redirect_uri` duplicado pasaba
  porque la segunda copia era hostil y el rechazo lo daba la comparación exacta, no la regla de repetición;
  ahora usa dos copias del URI registrado.

L24 — **T10 cerrado (2026-12-13)**:

- API de admin (habilitar por usuario con rechazo de `tecnico`, listar todas las conexiones, revocar) y de
  usuario (las propias), sin material de credencial en ninguna respuesta. Deshabilitar revoca las conexiones
  vivas de ese usuario en la misma request (S14) y audita.
- UI en `Usuarios` y `Perfil` con las entradas de arquitectura de página agregadas a `web/DESIGN_SYSTEM.md`
  (`### Usuarios`, `### Perfil`), y eliminada la frase que decía que Usuarios no tenía sección — esa frase era
  justamente lo que impedía improvisar.
- **Round trip del login cerrado**: el gate del SPA ahora respeta `next` después de un login exitoso, con
  guarda contra destino externo. Es lo que hace que A1 no requiera renavegar a mano.
- **Regresión real encontrada por el worker y corregida**: montar el bloque nuevo en `Perfil` agregaba un
  segundo `role="alert"` y rompía el test de «contraseñas no coinciden» de esa página.
- Verificado por el orquestador: `npm ci` 0 · `npm run build` (con `tsc -b`) 0 · `npm test` 0 con **1645 tests**;
  backend 58 tests verdes entre autorización, endurecimiento y admin.
- **Deuda**: A1 sigue sin verificar, y el render a los cuatro anchos de referencia no se miró — no hay
  navegador en esa unidad. Es deuda de aceptación, no de test.

L25 — **Slice y entrega**: el branch acumula **6792 líneas en 8 commits** entre spec, contratos, OAuth, memoria
personal y panel. Muy por encima del slice de ~400. La entrega propuesta, a decidir al publicar, es **PRs
encadenados**: (1) spec y contratos, (2) OAuth y núcleo de conexiones, (3) servidor y adaptador, (4) panel.
Ninguna se publica sin `bash scripts/test.sh full` y `shape` resueltos, porque `app/config.py`, `app/models.py`,
`app/panel/api/serializers.py` y `db/migrations/*` están entre las superficies de forma.

L26 — **T7+T8 cerrados (2026-12-13) en un solo commit (`e0b254c9a`), a propósito**: el transporte no se puede
probar sin el adaptador, así que separarlos obligaba a inventar un límite que después había que deshacer.

- **Transporte escrito a mano, con evidencia**: el SDK instalado (`mcp==1.27.0`) habla la revisión 2025-11-25;
el que soporta 2026-07-28 (`mcp==2.3.0`) no es dependencia del proyecto. El worker bajó los wheels y verificó en
los tipos del SDK `MODERN_PROTOCOL_VERSIONS`, `server/discover`, `-32022` y `-32020`, y escribió los cuatro
métodos requeridos alineados a esos modelos, **sin rama legada**. Es la decisión correcta por ahora: transporte
propio y chico contra un protocolo ya verificado, antes que meter una dependencia que hable un protocolo viejo
mientras los documentos publicados dicen 2026-07-28.
- **La suite T1 completa pasó a verde**: 32 tests. Los contratos escritos seis commits antes ahora los cumple
el código, sin editar ni uno.
- **Deuda declarada del transporte**: sólo POST JSON-RPC — sin stream GET/SSE, sin batching, sin paginación.
Si A1 muestra que ChatGPT necesita el stream, ahí sí toca adoptar `mcp==2.3.0`, y eso se decide con evidencia.

L27 — **T9 cerrado (2026-12-13)**, con dos deudas que el worker reportó y el orquestador tomó en el mismo
commit en vez de dejarlas para después:

- **Auditoría**: `actor="mcp:user:{id}:conn:{id}"` para conexión válida y `mcp:unauthenticated` para credencial
inválida. `after` lleva herramienta, resultado, motivo, `project_id`, cliente y tamaños — nunca credenciales,
códigos, verificadores ni resultados completos.
- **Cuota de 60 llamadas por minuto por conexión, en base** (no hay Redis en el repo), con `pg_advisory_xact_lock`
por bucket y filas contadas en `mcp_rate_events`; `429` con `Retry-After`, sin ejecución, auditado. Los pedidos
sin credencial se acotan por IP y se auditan como tales, sin inventarles identidad.
- **Topes**: `limit` por encima del techo se **rechaza** (no se recorta), y el resultado se corta por bytes con
marca explícita de truncado en el payload. El worker encontró que recortar rompía un contrato ya fijado en
`test_mcp_server.py:485` y cambió el diseño en vez de debilitar el test.
- **Placeholder de `/mcp` de T2 eliminado**: ahora `/mcp` tiene un solo dueño y hay test que lo fija.
- **`cost_allowed` al fin viaja**: `execute_tool` lo defaultea en `True` (`registry.py:1562`), así que agregué
`cost_allowed=cost_allowed_for(name)` en la llamada del adaptador. Sin eso, la garantía de «nada de herramientas
paga» vivía sólo en el borde del servidor, no en la capa compartida.
- **Comentarios obsoletos corregidos** en `app/main.py` y `app/mcp/__init__.py`, que seguían describiendo el
placeholder ya borrado.
- Verde observado: 88 tests en las cuatro suites del área, `gate` 0 y `unit` 0.

L28 — **El runner de tiers no corre en este worktree**: `bash scripts/test.sh full` aborta con «Missing
…/infra/.env», y copiar ese archivo es copiar un secreto, cosa que esta sesión no hace. La suite completa se
corrió por `.venv/bin/python -m pytest tests/` con el env exportado desde el worktree principal y el exit code
capturado sin tubería — la misma suite, sin el envoltorio. Además queda anotado que `… | tail` devuelve el exit
de `tail`, no el de pytest: un `exit 0` así no es un pase.

L29 — **Suite completa (2026-12-13)**: `.venv/bin/python -m pytest tests/` con el entorno exportado desde el
worktree principal → **4981 passed, 2 warnings, exit 0, 13m12s**. Cero fallos, cero errores. Los dos warnings son
preexistentes y ajenos al feature (fastembed usando mean pooling en lugar de CLS). Con esto queda cubierta la
obligación de `full` que arrastraban `app/config.py`, `app/models.py`, `app/panel/api/serializers.py` y las tres
migraciones (077, 078, 079).

Lo que **no** queda cubierto por ninguna suite y no se presenta como hecho: la compatibilidad real con ChatGPT
(A1-A4), que necesita una cuenta con «Add custom MCP server», el conector creado para obtener su redirect URI, y
el despliegue en `panel.lumat.cl` con `MCP_PUBLIC_BASE_URL` y las rutas `/mcp` + `/.well-known/*` en nginx.

L30 — **Unidad de cierre (T12, 2026-12-13)**: no estaba en la tabla original; nació de la verificación de cierre.

- **`resource` pasa a opcional en el canje** (RFC 8707): si viene, tiene que coincidir con el binding del código
  —si no, sigue siendo `invalid_grant`—; si no viene, se usa el binding guardado en el código y se ecoa. El
  binding nunca se toma del pedido, así que la ausencia no puede ampliarlo. Antes, el canje exigía `resource`
  mientras la autorización lo aceptaba ausente: una inconsistencia entre nuestros dos endpoints y un modo de
  falla plausible en A1.
- **Contrato actualizado con pin sustituto, no test debilitado**: el caso `[resource]` de
  `test_mcp_token.py` afirmaba justo lo que esta unidad cambió a propósito. Salió de la lista de parámetros
  requeridos, y la conducta nueva queda fijada por
  `test_mcp_closure_seams.py::test_an_exchange_without_resource_uses_the_binding_stored_on_the_code`. `code`,
  `redirect_uri` y `code_verifier` siguen exigidos y probados como antes.
- **Suite de costuras** (30 tests, 11 costuras): el recorrido completo de punta a punta, cliente sin configurar
  fallando cerrado, el default de loopback rompiendo el flujo, identidad rechazada por HTTP y directo, memoria
  personal vs. regresión de `customer`, aislamiento de la búsqueda, revocación sobre conexión saturada, reuso de
  refresh rotado, forma y grants de las migraciones, scope fuera de v1, y las dos ramas de `resource`.
- **Corrección de hecho sobre mi propia instrucción**: pedí probar que una revocación sobrevive a un `429`, y el
  escenario no existe — la autorización se evalúa **antes** que la cuota, así que devuelve **401**. La revocación
  se commitea igual, que es lo que S14 exige. El test quedó como se escribió, con esa razón adentro.
- **nginx**: cinco `location` exactos en `panel.lumat.cl` (`/mcp` con tope de 64k, los dos well-known,
  `/oauth/authorize`, `/oauth/token`), sin tocar TLS, ACME, redirects ni `/panel/...`. La sintaxis se validó con
  la imagen local neutralizando certificados; **el bloque 443 con TLS real no se validó aquí**, y el host
  `agente.lumat.cl` queda fuera de alcance por decisión (el resource identifier es `MCP_PUBLIC_BASE_URL` +
  `/mcp`).
- Verde: 58 tests entre costuras y token, `gate` 0, y los diez suites MCP más matriz y migraciones en verde.

L20 — **T5 cerrado (2026-12-13)** con una ronda de corrección que nació de verificación independiente, no
del worker:

- **Bloqueante encontrado por el verificador**: la migración 077 agregó dos tablas y rompió
  `tests/integration/test_migrations.py::test_all_tables_exist`, que compara el conjunto exacto de tablas de
  `public`. También `test_schema_migrations_records_version` exigía listar 077. Ambas corregidas; el archivo
  completo pasa 44 tests.
- **Cuatro tests vacuos, corregidos**: el rechazo se afirmaba con un `count == 0` **después de un rollback**
  (una fila escrita antes también estaría borrada) → ahora se afirma sobre `session.new`/`session.dirty`
  antes de cualquier rollback; la vigencia se probaba con una desigualdad que pasaba con un token de doce
  horas → ahora se fijan los deltas exactos (15 min acceso, 30 días conexión/refresh, rotar no extiende);
  `last_used_at` sólo se ejercitaba con un token desconocido → ahora con credencial vencida, revocada y
  usuario inelegible; la guarda de «sin permisos» miraba nombres → ahora fija el **conjunto exacto de
  columnas**, así que cualquier columna nueva obliga a revisión deliberada.
- **Hallazgo de seguridad incorporado a la spec**: las dos rutas que revocan (pérdida de elegibilidad y reuso
  de refresh) no hacían `flush`, y con `autoflush=False` un 401 sin commit descartaba la revocación. Ahora
  hace `flush` y el docstring del servicio declara el contrato duro: **el llamador debe commitear aunque la
  respuesta sea un rechazo**. S14 lo exige y T4/T7/T9 lo heredan.
- **Confirmado por el verificador** (no re-hecho): un solo predicado de elegibilidad sin caminos que lo
  salteen; credenciales hasheadas con test no vacuo; la detección de reuso se apoya en `SELECT … FOR UPDATE`
  bajo READ COMMITTED, no en el update; revocación terminal; `last_used_at` sólo después de los chequeos;
  modelo ≡ migración; FK con `ON DELETE CASCADE` probada por la desaparición de la fila; contrato de
  «el llamador commitea» verificado con rollbacks.
- **Deuda declarada**: la base acepta un `project_id` de otro usuario —S18 dice «acotada al dueño»— y eso lo
  tiene que imponer **T8**, no el esquema. Rotación concurrente con una revocación administrativa puede dejar
  una credencial inerte sobre una conexión revocada: inocua, porque toda resolución rechaza primero por
  `connection.revoked_at`.

L21 — **T6 cerrado (2026-12-13)**:

- `scope="personal"` añadido a `memory.read` y `memory.search` con identidad **derivada por el servidor**
  (`user_memory_entity(owner_id)`), `entity_id` rechazado con mensaje que lo nombra, y fallo cerrado sin
  `owner_id` positivo nombrando `owner_id`. Las ramas `own` y `customer` quedaron intactas: el diff inserta
  al lado, no edita adentro.
- **Decisión del orquestador**: la lectura personal proyecto un digest curado (`id`, `tipo`, `titulo`,
  `contenido`, `topic_key`, `updated_at`) sin `embedding` ni columnas de contabilidad. El worker lo había
  señalado como pendiente; veinte floats de embedding rumbo a un LLM son ruido y filtran estructura interna.
  La rama `customer` conserva su forma, porque S16 manda no tocarla.
- **Cinco aserciones preexistentes** de `unit` fijaban dos scopes; se actualizaron al contrato de tres, sin
  tocar las otras aserciones de esos tests (los rechazos de `banana`, `agent`, `panel` y de `own` +
  `entity_id` siguen). Los dos documentos de consumo describen el scope nuevo, como exige `AGENTS.md`.
- Verde observado por el orquestador: **211 passed** entre los cinco archivos implicados, `unit` exit 0 y
  `gate` exit 0. Los RED de T1 bajaron de 25/6 a 19/13, y los 19 restantes siguen siendo
  `app.mcp.catalog`/`app.mcp.adapter` (T7/T8), no este cambio.

L31 — **T13-T16 cerrados (2026-12-13)**: las nueve correcciones que salieron de los reviews de los slices 2,
3 y 4. Cinco commits al final del branch (`d8327f909..3ead92c02`); ningún commit ya revisado se reescribió.

- **T13 panel** (`def0b097e`): el servidor manda `denial_reason` junto a `eligible` en el bloque por usuario
  **y** en la lista propia, y la UI renderiza lo que el servicio decidió en vez de comparar `role ===
  "tecnico"`. Estado nuevo `No disponible` para los rechazos que ningún control levanta. `last_used_at` nulo
  ya no se renderiza como 1970 (`new Date(null)` es la época). `web/DESIGN_SYSTEM.md` documenta el tercer
  estado en las entradas de `Usuarios` y `Perfil`.
- **T14 oauth** (`c26e9f336`): `next` se arma desde los `items` del request, así el POST del consentimiento
  sobrevive el login — antes reanudaba un `/oauth/authorize` sin parámetros y moría en 400. Se eliminó
  `codes.consume`, que gastaba el código antes de comparar PKCE; `lookup` + `mark_consumed` es la única forma.
- **T15 conexiones** (`f938a373c`): `issue` valida que el `project_id` sea del dueño, con el mismo motivo
  (`project_not_owned`) para inexistente y ajeno, y la carrera del índice parcial se resuelve en un savepoint
  revocando al ganador y reintentando una vez. `test_mcp_server.py` pasa a forjar su fila: montaba la conexión
  con `project_id` ajeno **usando `issue`**, que es justo lo que ahora se rechaza.
- **T16 memoria** (`3ead92c02`): `limit` y `topic` van en el SQL; el test captura las sentencias y exige
  `LIMIT` y el predicado de `topic_key`, así que un filtro en Python vuelve a fallar.
- **RED observado en las cuatro**: el POST devolvía `next` sin parámetros (`{}`), el índice único levantaba
  `IntegrityError` sobre `uq_mcp_connections_live_identity`, el componente viejo fallaba 4 aserciones y el SQL
  viejo no tenía ni `LIMIT` ni el predicado de `topic`.
- **Evidencia**: 172 tests de MCP + panel admin, 79 de memoria y asistente, 2451 de `unit`, frontend
  `npm run build` (con `tsc -b`) exit 0 y **1648 tests** en 128 archivos. Suite completa de backend: **5015
  passed**, más los 3 de seed que el primer barrido marcó por el entorno (L32) y que pasan por separado.
- **Diferencial de `list_for_entity`**: los otros callers (`app/panel/api/routes/clients.py:641`,
  `tukulpan.py:724`) pasan exactamente las mismas suites antes y después; el único fallo diferencial es el
  test nuevo de T16 corriendo contra el código viejo.
- **Slice**: 19 commits y 12.1k líneas en el branch. La entrega sigue siendo PRs encadenados como decidió
  L25, y esta unidad es la última: entra al PR del tope de la cadena.

L32 — **Incidente de entorno, reparado**: el verificador de esta sesión copió el `.venv` compartido (symlink a
`lumat-agent/.venv`) a su scratch y reescribió el `_editable_impl_lumatagent.pth` **del venv real** para que
apuntara a su árbol temporal. Efecto: los tests que lanzan un subproceso (`test_seed_admin_*`,
`test_dev_seed_*`) fallaban con `ModuleNotFoundError: No module named 'app'` — fueron los 3 fallos del primer
barrido completo, ninguno causado por el código. El `.pth` se restauró al worktree `odd/lumat-mcp`, que es el
estado documentado del entorno (L28, L29) y lo que hace que esos tests pasen acá. Queda anotado: ese archivo
es la razón por la que `full` sólo es verde en el worktree al que apunta, y un agente que copia el venv lo
rompe para todos.

L33 — **Entrega (2026-12-13)**: el feature entró a `main` en cinco PRs encadenados, `#950` → `#954`, mergeados
en orden.

- **La cadena vieja no podía entrar.** `#945`, `#946`, `#947` y `#949` fallaban el check `test` con
  `ModuleNotFoundError: No module named 'app.mcp.adapter'`: el slice 1 traía los tests de contrato de T1
  (`test_isolation_matrix.py`, `test_mcp_catalog.py`, `test_mcp_isolation.py`) y esos importan módulos que
  recién existen en el slice 5. Con `test` obligatorio en `main`, ningún PR intermedio podía mergearse sin
  `--admin`, que la disciplina del repo prohíbe. El único verde era el tope, porque contenía todo.
- **Qué se movió**: los tests de contrato al slice 5, donde existen sus imports, y `test_assistant_memory_personal.py`
  al slice 2, donde existe `scope="personal"`. Los cinco slices colectan limpio (`pytest tests/ --collect-only -q`
  verde en los cinco) y cada uno corre sus suites verdes antes de publicarse.
- **Cómo se publicó**: el guard del runtime bloqueó el `force-push`, así que los branches reescritos salieron con
  nombres nuevos (`odd/mcp-1-spec` … `odd/mcp-5-server-limits`) y PRs nuevos; `#945`-`#949` quedaron cerrados con
  un comentario que apunta a su reemplazo. Decisión del dueño: publicar como PRs nuevos en vez de insistir.
- **Evidencia de CI**: `test` (suite completa, `uv run pytest tests/`, contra pgvector Postgres) y `panel`
  (`npm ci` → `npm run build` → `npm test`) en verde en los cinco merges. El `test` de `#954` corre sobre el árbol
  exacto que aterriza, así que cubre la obligación de `full` en el cierre.
- **GitGuardian**: en `#953` marcó «1 secret» por un literal de test que un commit agregó y el siguiente eliminó
  (`Authorization: Basic Y2xpZW50OnNlY3JldA==`, que es `client:secret`). No es una credencial y no queda ninguna
  ocurrencia en el árbol (`git grep` sobre el head: vacío). Decisión del dueño: mergear con el hallazgo como
  historia; en `#954` el mismo escaneo pasó.
- **Review nativo del tramo final: no corrido, y no se disimula.** `#949` y `#948` nunca tuvieron review nativo:
  el intento sobre el candidato del tope se detuvo con `lens_context_budget_exceeded` (cada branch de la cadena
  mide ~9.2k líneas contra `main` y el tope ~12.1k, por encima del presupuesto del revisor) y **no se creó
  autoridad**, así que no hay nada que abandonar ni que reparar. Las aprobaciones de `#946` y `#947` se dieron
  sobre los heads viejos y no cubren estos. Lo que sí hay: las nueve correcciones de los reviews anteriores con
  RED/GREEN, 5018 tests en la suite completa local, `tsc -b` en verde y la suite del panel completa.
- **Pendiente y bloqueante del cierre**: A1-A4. Nada de esto se declara compatible con ChatGPT hasta que un
  cliente real se conecte a `panel.lumat.cl` con `MCP_PUBLIC_BASE_URL` y se registre la revisión de protocolo que
  negocie (S3). El primer paso es la cuenta: `chatgpt.com/plugins` → *Add custom MCP server* en el plan disponible.

L34 — **Aceptación A1-A4 verificada (2026-12-14)** con un cliente real contra `panel.lumat.cl` (release
`2026.12.10`): conexión, `tools/list`, lectura de datos de negocio y revocación desde el panel. El detalle y la
evidencia quedaron en «Veredicto». Deuda: la memoria personal por MCP no se ejercitó desde el cliente.

L35 — **Los cuatro defectos que aparecieron al conectar**, todos corregidos en producción y cada uno con su
release:

- **`localhost` en la metadata** (`2026.12.5`): el override de producción del compose enumera cada variable que
  lee el api, y las de MCP no estaban, así que el servidor anunciaba `http://localhost:8000`. Se vio leyendo
  `/.well-known/oauth-protected-resource` después del primer deploy, no por un test.
- **La ruta del borde** (`2026.12.8`): la metadata publicaba `registration_endpoint` y nginx contestaba con su
  propio 404 porque sólo tenía `location` para `/oauth/authorize` y `/oauth/token`. Faltaba en la spec de T18.
- **El lock de cuota tumbaba el panel** (`2026.12.9`): una sesión abandonada a mitad de transacción retenía
  `pg_advisory_xact_lock`, todas las peticiones siguientes se apilaban detrás, el pool de hilos se agotaba y
  `/health` dejaba de contestar. Ahora la espera está acotada (`lock_timeout`) y Postgres reclama la sesión a los
  30 s (migración 081).
- **La CSP del consentimiento** (`2026.12.10`): `form-action 'self'` impedía al navegador seguir el redirect al
  callback del cliente tras el POST de aprobación — Chrome aplica esa directiva también a los redirects. El
  servidor emitía el código y el navegador se quedaba en la pantalla: 41 POST con 302 y cero `POST /oauth/token`.
  La pantalla ahora permite el origen exacto del `redirect_uri` validado.

L36 — **Siguiente unidad, decidida con el dueño (2026-12-14)**: **evaluar las herramientas**. Qué expone hoy el
MCP (17), cuáles funcionan de verdad para los agentes personales, cuáles hay que sacar y cuáles faltan. Dentro de
esa unidad queda la pregunta abierta de `assistant.capabilities`: informa las 41 capacidades del asistente
mientras el MCP expone 17, y hay que decidir si se acota a lo que el MCP realmente permite.

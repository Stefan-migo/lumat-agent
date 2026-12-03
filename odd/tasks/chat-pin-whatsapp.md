# chat-pin-whatsapp

Branch `odd/chat-pin-whatsapp`, worktree `../lumat-agent-odd-chat-pin-whatsapp`.
Origin: block D of the review of production conversations 53 and 54, handed off with block C
(`odd/tasks/chat-seleccion-horario.md`) after A, B and E landed.
Out of scope: block C (slot selection) and the coverage gate's KB gap recorded as L10 of block E.

## Specs

S1 — **A pin is stored and drawn.** A WhatsApp `location` message keeps its coordinates, its label
and its address, and the panel shows it as a map link instead of an empty bubble. Owner's words:

> ingest.py:118-126 mapea location pero deja text=None/media_url=None (las coordenadas quedan solo en messages.payload); … to_message_dict (serializers.py:89-115) no expone payload, por lo que el panel dibuja una burbuja vacía (ConversationThread.tsx:37-43).

S2 — **A pin opens a turn.** The bot does not stay silent when the pin arrives:

> ingest.py:709-716 no abre turno, así que el bot ni se entera

and the promise block B shipped stops being empty:

> Al implementarlo, el texto capture_address_pin_offer del bloque B deja de prometer algo vacío.

Concretely: the pin is acknowledged, and when capture is asking for the address the pin **is** the
address — the coordinates land in the `Customer.direccion_lat` / `direccion_lon` columns that already
exist for exactly this, and the field stops being asked.

S3 — **One Maps URL authority.** The link the panel draws is built by one helper. Today the operator
pages repeat the same literal:

> Ya existe el patrón de anchor a Google Maps, del lado operador: AppointmentDetail.tsx:261, AgendaPage.tsx:286, TechnicianAgenda.tsx:100.

S4 — **Nothing else moves.** Text, media, sticker and other message types keep their ingest mapping,
their turn behaviour and their panel rendering byte for byte.

## Tasks

- T1 — `app/webhook/ingest.py`: the location mapping keeps what the pin carries (coordinates, name,
  address, url) in the row the panel reads, and the turn predicate accepts a location message. S1-S2.
- T2 — `app/chat/nodes/capture.py` (or the node that owns the address step): a pin received while the
  address is pending fills it from the pin and writes the coordinates. S2.
- T3 — `app/panel/api/serializers.py` + the panel component: expose the pin and render it as a map
  link. S1.
- T4 — one Maps URL helper in the web app, replacing the three literals. S3.
- T5 — tests: ingest mapping, the turn opening, the capture write, the serializer shape, and the panel
  render; plus the S4 regressions for the existing message types. S1-S4.

## Log

L1 (owner's handoff, verbatim, block D):

> **Bloque D — pin de WhatsApp**
>
> Hoy no funciona, en tres puntos: ingest.py:118-126 mapea location pero deja text=None/media_url=None (las coordenadas quedan solo en messages.payload); ingest.py:709-716 no abre turno, así que el bot ni se entera; y to_message_dict (serializers.py:89-115) no expone payload, por lo que el panel dibuja una burbuja vacía (ConversationThread.tsx:37-43).
>
> Ya existe el patrón de anchor a Google Maps, del lado operador: AppointmentDetail.tsx:261, AgendaPage.tsx:286, TechnicianAgenda.tsx:100.
>
> Dato útil: en producción hay cero mensajes location hasta hoy, así que no hay ejemplos reales para calibrar el payload. Al implementarlo, el texto capture_address_pin_offer del bloque B deja de prometer algo vacío.

L2 (measured state, read-only, before any edit):
- The module is `app/webhook/ingest.py` (singular). `:117-127` maps `"location": MessageType.LOCATION`
  and `_MEDIA_TYPES` (`:127`) excludes it; `normalize_message` (`:142-164`) branches only for text,
  platform types and media, so a location keeps `text=None`, `media_url=None`, `caption=None` with the
  whole Meta object in `Message.payload` (`payload` is JSONB, `app/models.py:412`).
- The turn predicate is `app/webhook/ingest.py:709-714`: non-`OTHER` **with text**, or in
  `MEDIA_EVIDENCE_TYPES` (`app/chat/nodes/handoff_gate.py:42-44`). Location has neither, so the row is
  still marked `PROCESSED` (`:719-720`) and `run_conversation` is never called.
- `to_message_dict` (`app/panel/api/serializers.py:99-125`) passes `msg_type`, `text`, `media_url`,
  `media_available`, `filename`, `size_bytes`, `caption`, `media_download_url`, delivery fields and
  `created_at` — no coordinates. Served by `GET /conversations/{conversation_id}`
  (`app/panel/api/routes/conversations.py:396`, messages at `:423`).
- `web/src/components/pages/ConversationThread.tsx:37-43` computes `hasMedia` from `media_url` /
  `media_download_url` / five media types, so a location falls through to an empty bubble with only
  its timestamp (`:68-75`). `web/src/types.ts:388` types `msg_type` as a plain string.
- No shared Maps helper exists: `https://www.google.com/maps/search/?api=1&query=<address, comuna>` is
  literal in `AppointmentDetail.tsx:261`, `AgendaPage.tsx:286` and `TechnicianAgenda.tsx:82/100`; the
  CSS class is `.address-link` (`web/src/components/primitives/primitives.css:1424-1426`).
- `Customer.direccion_lat` / `direccion_lon` already exist, nullable, documented as "the coordinates
  stay nullable until a location pin supplies them" and currently written by
  `app/services/address_validation.py` (`app/models.py:262-276`). The destination is built; the path
  is not.
- `capture_address_pin_offer` is `"O si te es más fácil, puedes enviarme tu ubicación con el pin de
  WhatsApp."` (`app/services/settings.py:302`, no placeholders at `:368`), rendered by
  `_address_reask_question` (`app/chat/nodes/capture.py:928-931`).
- No test anywhere covers a location message: `tests/integration/test_webhook_ingest.py` has text and
  media cases only (`:163-208`), `tests/webhook_helpers.py` (`message()` `:34`, `payload()` `:44`,
  `post_message()` `:55`) builds text payloads only, and there is no `to_message_dict` unit test.
- Zero `location` rows in production so far, so the payload shape is Meta's contract, not a sample:
  `{"from", "id", "timestamp", "type": "location", "location": {"latitude", "longitude", "name",
  "address", "url"}}`, every field optional but `latitude`/`longitude`.
- A location row already marked `PROCESSED` will not be retried by the sweep, so pins received before
  this lands can only be consumed by re-reading `payload`, never by re-delivery. Recorded as a
  boundary, not part of this block.

L3 (constraints):
- `latitude` / `longitude` are written only when both parse as numbers inside their valid range; a pin
  that carries anything else is acknowledged but writes no coordinates (no half-filled pair).
- The address the pin supplies is the pin's `address`/`name` when present; with neither, the
  coordinates are stored and the textual address stays pending, because a coordinate is not an address
  a technician can read.
- The Maps helper takes what the caller has (address text, or coordinates) and produces one URL shape;
  the operator pages keep their current URL byte for byte so their existing tests still pin it.

L4 (implementation, T1-T2): one reader, `app/services/location.py: read_pin`, is now the only place
that validates a pin. `capture` and the panel serializer both call it, so the range checks, the bool
guard and the "never half a pair" rule exist once. Capture turns the pin into the pending address
(`address` → `name` → a readable coordinate pair) and writes the coordinates through
`update_captured_data` (`direccion_lat` / `direccion_lon`), not beside the customer write. The
address outcome stays `direccion_estado="cliente"`, the value the schema already uses for a
customer-supplied, unvalidated address.

L5 (implementation, the two corrections the parent required): a pin is acknowledged only when it was
consumed — an unusable pin re-asks the address with no false "Recibí tu ubicación"; and a pin whose
coordinates are unreadable but whose `address`/`name` is usable still answers the address question,
because a readable street is what the technician needs and only the coordinate pair is skipped.

L6 (end-to-end proof, not a node call): `tests/integration/test_webhook_ingest.py::
test_location_webhook_pin_reaches_pending_address_capture` posts a real Meta location payload to the
webhook for a conversation with the address pending, and asserts the stored `Customer.address`, the
coordinate pair, the captured field, the cleared `_pending` and the message marked `PROCESSED`. The
turn predicate change in `app/webhook/ingest.py` adds `MessageType.LOCATION` alone:
`MEDIA_EVIDENCE_TYPES` stays untouched, because a pin is not evidence media. `ConversationState`
carries `payload` only for location entries, so no other message type widens.

L7 (implementation, T3-T4): the serializer exposes `location` only when `read_pin` returned a full
pair, so the panel never receives half a coordinate. `web/src/lib/maps.ts: mapsUrl` is the one Maps URL
builder; `AppointmentDetail`, `AgendaPage` and `TechnicianAgenda` now call it and their existing URL
assertions were not edited — the tests in `web/src/lib/maps.test.ts` pin the same three URLs byte for
byte. `ConversationThread` reuses `.address-link` and renders a pin as a link; a pin with invalid or
missing coordinates renders no link either in the API response or in the component.

L8 (gates): backend `bash scripts/test.sh focused` on webhook ingest, chat capture, address validation
and the conversation API → 109 passed; `bash scripts/test.sh quick` → exit 0. Panel `npm test` → 123
files / 1.478 tests passed; `npm run build` (which runs `tsc -b`) → exit 0.

L9 (independent verification, 2026-12-03 — no blockers, two advisories):
- Holds, with probes: `read_pin` never returns a partial or non-finite pair (bool, `91`, `181`, `"nan"`,
  `"inf"`, `location` that is not a dict), and a pin with a usable label and broken coordinates writes
  the address with the pair NULL; `MEDIA_EVIDENCE_TYPES`, `handoff_gate` and `booking` are untouched
  (`git diff` empty), a pin is not media evidence and does not trip the complaint gate; a pin in a
  human-owned conversation is silent and consumed; the sweep processes a location row once; and the
  bubble HTML for text, image, sticker and audio is byte-identical to `05b0ba7f2`.
- Advisory 1, deliberate and now pinned: a pin arriving while consent is being re-asked charges the
  consent budget, so two pins escalate to `consent_unclear` → a human. That state is new (before this
  block a pin did nothing), and it is parity with stickers, so it stays and a test says it is on
  purpose.
- Advisory 2, already the L2 boundary: a pin consumed when the address is not the pending field is
  marked `PROCESSED` and its address is not reused later.
- Duplicated rule removed: `ConversationThread` re-implemented the finiteness and range check beside
  `read_pin`; it is now `hasValidCoordinates` in `web/src/lib/maps.ts`, the client's single predicate,
  used once.
- The verifier reported three local `test_api_conduct_settings` failures that do not reproduce on a
  clean test database: its probes had truncated tables in this worktree's DB. `test-db.sh down && up`
  then the file alone → 13 passed. Environment, not the change; CI on `7297760d0` was green.

L10 (promoted probes): nine verifier probes are committed tests — `test_location_pin.py` (pair
validation matrix), `test_capture_address_validation.py` (unusable coordinates write no pair; a later
extracted address cannot drift from the stored pair; re-ask without writing when another field is
pending; the deliberate consent escalation), `test_webhook_ingest.py` (silent pin in a human-owned
conversation; one-time sweep), `test_api_conversations_media.py` (invalid coordinates never exposed),
and the panel's "a pin the API could not validate" rendering case.

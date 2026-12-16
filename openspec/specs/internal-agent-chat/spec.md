# Internal Agent Chat Specification

## Purpose

Provide persistent conversations with the agent for every authenticated panel role, with role-based tool authorization and owner-scoped threads and project namespaces.

## Requirements

### Requirement: IAC-1 — Role-Bound Threads

The system MUST allow every authenticated panel role to reach internal agent chat, MUST persist threads and messages, and MUST audit creation and message actions. It MUST preserve per-role tool authorization and MUST NOT expose another user's threads, projects, or data.

#### Scenario: Authorized thread

- GIVEN an authenticated panel user
- WHEN they open or send a message in an internal thread
- THEN the thread and message are persisted and the action is audited

#### Scenario: Non-admin role reaches chat without privilege escalation

- GIVEN an authenticated operador or tecnico
- WHEN they request an internal agent thread or project namespace
- THEN the server permits the request only within their owner scope and their role's tool allowlist
- AND it MUST NOT expose privileged tools or another user's data

### Requirement: IAC-2 — Context Boundary

The agent MUST use the separate `AssistantState` graph for panel requests and persist SDB phase, approval, execution, evidence, cost diagnostics, checkpoints, thread state, and artifacts in the existing boundary. SDB writes MUST use `_run_sdb_tasks` as the only durable runner, with approval canonically `consumed`; the graph MUST NOT create a second runner or bypass `execute_tool`. (Seams: `app/chat/assistant/graph.py:69-115`, `app/services/agent_chat.py:79-80,608-610`; unit and integration tests MUST prove canonical routing and no bypass.)

#### Scenario: Canonical approved execution

- GIVEN an approved SDB write plan
- WHEN execution starts
- THEN the consumed approval reaches the canonical runner and every write reaches `execute_tool`

#### Scenario: Recovery state

- GIVEN a run has persisted checkpoints and thread state
- WHEN the thread resumes
- THEN the same frozen plan determines only incomplete work

### Requirement: IAC-15 — Trusted Approval Execution Context

The internal chat boundary MUST preserve the approval execution contract of AT-20: the authenticated actor resolved once at dispatch, the server-captured execution context and digest persisted in the same conditional UPDATE that consumes an approval, refusal of obsolete or mismatched approvals, and `operation_id` idempotency. Panel contracts MUST NOT change silently; panel-initiated conversation and messaging services keep their existing behavior.

#### Scenario: Stale approval is refused without execution

- GIVEN a pending approval whose authenticated actor, thread scope, preconditions or recipient changed after issuance
- WHEN the owner approves it
- THEN consumption is refused with an explicit error, the approval stays pending, and no tool executes

#### Scenario: Context travels with the consumed approval

- GIVEN an approved write plan
- WHEN the approval is consumed
- THEN the stored approval carries its execution context, digest and `operation_id` written by the same conditional UPDATE as the consumed status

### Requirement: IAC-14 — Grounded Knowledge Responses

The panel assistant MUST answer every non-tool turn through the responder: no fixed sentence may replace
the model's answer and no path may end the turn with a canned refusal. Before answering a
non-conversational turn that has no tool evidence, it MUST retrieve knowledge-base evidence and MUST pass
non-empty chunks to the responder in a bounded `<kb>` block.

A turn that already executed a tool step MUST answer from that step's evidence and MUST NOT be routed to
knowledge-base retrieval, whether the step succeeded or failed: the result is the turn's evidence.

When retrieval returns no chunks and the turn has no tool evidence, the responder MUST run under an
explicit no-evidence directive: it MUST state what it understood, which source it checked or would need,
that it has no evidence for the answer, and the operator's concrete next step. It MUST NOT assert prices,
policies, schedules or any other business fact without evidence, and MUST NOT claim an action that no
tool result of the turn supports.

Short purely social messages MAY remain conversational, and a greeting-prefixed knowledge question MUST
NOT be exempt.

When retrieval itself fails, the assistant MUST report the knowledge base as unavailable with degraded
evidence and MUST NOT present the failure as an absence of evidence.

#### Scenario: Knowledge question with evidence

- GIVEN a non-conversational panel question with no tool step
- WHEN retrieval returns non-empty knowledge-base chunks
- THEN the responder receives them in a bounded `<kb>` evidence block and answers from that block

#### Scenario: Knowledge question without evidence

- GIVEN a non-conversational panel question with no tool step
- WHEN retrieval returns no non-empty chunks
- THEN the responder runs with the no-evidence directive and no fixed sentence replaces its answer
- AND the answer states what it checked, that it lacks the evidence, and the operator's concrete next step

#### Scenario: Turn with its own tool evidence

- GIVEN a turn that already executed at least one tool step
- WHEN the reply is not another tool call
- THEN the responder answers from that step's evidence and knowledge-base retrieval is not consulted
- AND a failed step explains the failure instead of a fixed refusal

#### Scenario: Knowledge base unavailable

- GIVEN a non-conversational panel question
- WHEN knowledge-base retrieval fails
- THEN the assistant returns the knowledge-base-unavailable message with `degraded` evidence and does not call the responder
- AND it MUST NOT present the failure as an absence of evidence

#### Scenario: Conversational exemption

- GIVEN a short purely social message
- WHEN the panel assistant handles it
- THEN it remains conversational and a greeting-prefixed knowledge question is not exempt

(Previously: an empty retrieval returned a deterministic clarification without calling the responder, and
a turn that had already run a tool lost its evidence to the same path.)

### Requirement: IAC-3 — Panel States

The panel MUST render normal, Cortex active/closed, SDB approval-pending, phase, checkpoint, verification, delivery, blocked, success, and error states without losing persisted messages or recoverable assistant metadata. A blocked result MUST remain a completed internal reply.
(Previously: panel states covered ordinary assistant lifecycle states only.)

#### Scenario: SDB recovery

- GIVEN a persisted SDB run is paused at approval or a checkpoint
- WHEN the administrator reloads the thread
- THEN the phase, approval state, and next recoverable action remain visible

#### Scenario: Cortex recovery

- GIVEN a persisted active or closed Cortex session
- WHEN the administrator reloads the thread
- THEN the indicator, status, report, and next recoverable action remain visible

#### Scenario: Stream failure

- GIVEN an SSE stream fails during a Cortex turn
- WHEN the panel reconnects or reloads
- THEN persisted state is authoritative and no partial phase is treated as complete

### Requirement: IAC-4 — Conversation Surface Presentation

`AgentChat` MUST present persisted messages with direction, identity, empty/loading/error states, recovery, and a composer while preserving approval and tier behavior. Transient streaming MUST NOT replace persisted history.
(Previously: the surface had a labeled composer and did not define the complete chat affordance contract.)

#### Scenario: Persisted messages render by role
- GIVEN an authorized response contains agent and administrator messages
- WHEN the thread renders
- THEN each message has a testable author label, directional semantics, and reused avatar/identity treatment

#### Scenario: Empty and processing states
- GIVEN the persisted thread is empty or `sendChatMessage` is processing
- WHEN `AgentChat` renders
- THEN a labeled empty or processing status is visible and the composer is disabled while processing

#### Scenario: Failed message is recoverable
- GIVEN sending fails or returns a failed message
- WHEN the error renders
- THEN an alert and `Reintentar` affordance appear, submitted content remains recoverable, and persisted messages are not discarded

### Requirement: IAC-10 — Explicit Threads and Accessible Planning

Opening the assistant MUST NOT create a thread. Thread creation SHALL be explicit through `Nuevo chat`. Planning SHALL open in an accessible in-app dialog, not a browser prompt, and MUST preserve the existing open/close lifecycle.

#### Scenario: Visit without creation
- GIVEN an authenticated user opens the assistant without `thread_id`
- WHEN the page loads
- THEN no thread or audit row is created and `Nuevo chat` remains available

#### Scenario: Planning dialog
- GIVEN an authenticated user chooses planning
- WHEN the control is activated
- THEN an in-app dialog with Spanish label, keyboard focus, Escape, and cancel/confirm actions opens

### Requirement: IAC-11 — Conversation Affordances and Inline Evidence

The conversation MUST render plan approval and tool evidence inline, anchored to the message that produced them. The composer SHALL be one auto-growing bar with inline attachment, Enter-to-send, Shift+Enter newline, and disabled processing state. Messages MUST expose timestamp, copy, retry in place for failures, and a visible streaming cursor.

#### Scenario: Anchored execution output
- GIVEN a message produces a plan or tool evidence
- WHEN the conversation renders
- THEN its approval card or evidence disclosure appears directly in that message's flow, not above the list

#### Scenario: Composer and recovery
- GIVEN the composer contains text or a failed message exists
- WHEN the user presses Enter, Shift+Enter, or `Reintentar`
- THEN Enter sends, Shift+Enter inserts a newline, and retry resubmits in place while preserving content

### Requirement: IAC-12 — Thread Identity and Title Lifecycle

The navigator MUST expose titled, non-empty, owned threads with predictable ordering, active state, grouping, and relative timestamps, plus rename and confirmed delete. A title SHALL be generated once after the first assistant response only when NULL and cost mode is `normal`; generation MUST use `record_llm_cost`. Any failure or non-normal mode MUST use a truncated first-user-message fallback. `Thread #N` MUST NOT be user-visible.

#### Scenario: Title and fallback
- GIVEN the first assistant response is persisted and the title is NULL
- WHEN cost state is checked
- THEN normal mode generates and accounts for one title, while every other mode or failure stores/displays the free truncated first-user fallback

#### Scenario: Navigator actions
- GIVEN the user owns a populated thread
- WHEN the navigator is opened
- THEN the active item, `Hoy`/`Últimos 7 días`/`Anteriores`, relative time, rename, and delete-with-thread-name confirmation are available; empty threads are absent

### Requirement: IAC-13 — Preserved Execution Contracts

The assistant MUST preserve realtime streaming, approval, `active_run_id` recovery, attachments, planning open/close, the `?thread_id=` deep link, and tier behavior.

#### Scenario: Existing interaction contracts
- GIVEN an authorized user streams, approves, recovers, attaches, opens/closes planning, or follows `?thread_id=` at a supported tier
- WHEN the assistant handles the interaction
- THEN event, approval, recovery, attachment, lifecycle, deep-link, and responsive behavior remains functional

### Requirement: IAC-5 — Authorization and Context Non-Regression

The `AgentChat` presentation MUST remain inside the authenticated panel-role boundary and conversation graph/model context boundaries defined by IAC-1 and IAC-2. Visual roles, avatars, bubbles, and retry controls MUST NOT expose another user's thread data or privileged tools to an operador or tecnico.

#### Scenario: Non-admin roles remain tool- and owner-bounded
- GIVEN an authenticated operador or tecnico opens `AgentChat`
- WHEN the server authorizes the request
- THEN the caller may access only their own threads and projects and only tools in their role allowlist

#### Scenario: Authorized failure does not escalate context
- GIVEN an authorized user requests an unavailable privileged action through the internal chat
- WHEN the response is rendered
- THEN the existing refusal/escalation behavior remains unchanged and only the existing thread context is shown

### Requirement: IAC-6 — Compatible Token Streaming

The assistant MUST stream ordered plan, approval, tool, evidence, response, and error events over its authenticated panel-role SSE endpoint while retaining compatible thread endpoints and serialized fields. Stream tokens are transient presentation; persisted history and durable approval state are authoritative after completion, reconnect, or reload.
(Previously: compatibility required ordered SSE and persistence but did not define transient token authority after reconnect.)

#### Scenario: SSE and thread persistence coexist
- GIVEN an authorized panel user submits a message
- WHEN the assistant generates a response
- THEN SSE events identify the thread and the existing endpoint returns the persisted compatible thread shape

#### Scenario: Streaming failure
- GIVEN SSE delivery fails after a run starts
- WHEN the panel reconnects or reloads
- THEN no partial stream is treated as a complete response and persisted error or recovery state remains authoritative

#### Scenario: Existing endpoint remains safe
- GIVEN an existing client uses thread creation, retrieval, or message endpoints
- WHEN it calls them after the rollout
- THEN authorization, approval, and persistence contracts remain compatible

### Requirement: IAC-7 — Literal planning controls

The chat surface MUST send planning lifecycle changes only from its planning button or exact `/planning` commands; ordinary message text MUST NOT change thread mode.

#### Scenario: Close control

- GIVEN an active Cortex thread
- WHEN the administrator clicks Close session
- THEN the same literal lifecycle operation runs as `/planning close`

#### Scenario: Non-admin access preserves tool restrictions
- GIVEN an authenticated operador or tecnico requests assistant chat or its SSE stream
- WHEN authorization is checked
- THEN only the caller's own thread data is exposed and tool execution remains restricted by the role allowlist

### Requirement: IAC-8 — Honest SDB Conversation Delivery

Internal agent chat MUST present verified bounded outcomes for writes: success only when every frozen task completed and its durable evidence committed; otherwise it MUST present bounded failure or recovery evidence. It MUST NOT present `not-implemented`. (Seams: `app/services/agent_chat.py:139-148,622-639`, `app/chat/assistant/nodes.py:291-309`; integration tests MUST cover successful mutation, first failure, rollback, and recovery.)

#### Scenario: Successful write conversation
- GIVEN every frozen write task completed and persistence committed
- WHEN the conversation receives delivery
- THEN it presents the bounded verified evidence and no `not-implemented` status

#### Scenario: Failed or uncertain write
- GIVEN a task fails, persistence rolls back, or commit outcome is unknown
- WHEN delivery is requested
- THEN the conversation presents an honest bounded failure/error outcome and remains recoverable

#### Scenario: No second runner
- GIVEN an SDB write request enters graph or durable API routing
- WHEN execution is dispatched
- THEN only `_run_sdb_tasks` performs execution

### Requirement: IAC-9 — Bounded Thread List and Read

The internal chat API MUST expose authenticated-role-authorized, owner-scoped, bounded thread-list and thread-read data for the navigator, including stable identity, title or preview, updated time, selected state support, and run/approval or unread status where available. It MUST NOT fabricate planning sessions as conversation threads or expand write permissions.

#### Scenario: Authorized bounded list

- GIVEN an authenticated panel user requests internal threads
- WHEN the list is read
- THEN only a bounded, stable result is returned with fields sufficient for navigation

#### Scenario: Unauthorized or unbounded request

- GIVEN a caller requests another user's list or a client requests an unsupported unbounded page
- WHEN authorization or bounds are checked
- THEN the server rejects the request without exposing thread data

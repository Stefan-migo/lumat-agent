"""Panel memory payload: the row names the conversation it was captured from (F2a / S5).

The ficha's memoria eyebrow shows `CONVERSACIÓN #<id>` only when the payload carries the source
thread; `ClientMemories` falls back to the memory type otherwise. The value itself is written by
`app/services/tukulpan.py` (`origin_thread_id=str(conversation.id)`), so the serializer's only job is
to expose it — without renaming or dropping any field the panel already reads.
"""

from datetime import datetime, timezone

from app.models import Memory, MemoryStatus, MemoryType
from app.panel.api.serializers import to_memory_dict

CAPTURED_AT = datetime(2026, 11, 4, 12, 0, tzinfo=timezone.utc)


def _memory(**overrides) -> Memory:
    values = dict(
        id=9,
        scope="customer",
        entity_id="7",
        tipo=MemoryType.CUSTOMER_MEMO,
        titulo="customer_memo",
        contenido="el cliente prefiere contacto por la tarde",
        topic_key="customer_memo",
        pin=False,
        status=MemoryStatus.ACTIVE,
        origin_thread_id="42",
        created_at=CAPTURED_AT,
        updated_at=CAPTURED_AT,
    )
    values.update(overrides)
    return Memory(**values)


def test_memory_payload_exposes_the_conversation_it_came_from():
    payload = to_memory_dict(_memory())

    assert payload["origin_thread_id"] == "42"


def test_memory_payload_keeps_every_field_it_had_and_adds_only_origin_thread_id():
    payload = to_memory_dict(_memory())

    assert set(payload) == {
        "id",
        "scope",
        "entity_id",
        "tipo",
        "titulo",
        "contenido",
        "topic_key",
        "pin",
        "status",
        "origin_thread_id",
        "created_at",
        "updated_at",
    }
    assert payload["created_at"] == CAPTURED_AT.isoformat()


def test_memory_without_a_conversation_exposes_origin_thread_id_as_null():
    # A manual or agent-wide row has no source conversation; null is what makes the panel render its
    # own fallback instead of inventing an eyebrow.
    payload = to_memory_dict(_memory(origin_thread_id=None))

    assert payload["origin_thread_id"] is None

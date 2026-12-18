"""S6: conversation write descriptions name the responsible_id side effect."""

import pathlib

from app.chat.assistant.tools import registry

ROOT = pathlib.Path(__file__).resolve().parents[2]


def _collapsed(text: str) -> str:
    return " ".join(text.split())


def test_conversations_set_state_registry_description_names_responsible_id_side_effect():
    description = _collapsed(registry.TOOL_REGISTRY["conversations.set_state"].description)
    assert "when it is unassigned" in description
    assert "setting `responsible_id` to the acting operator" in description
    assert (
        "clears `responsible_id` only when it equals the acting operator's own assignment"
        in description
    )


def test_tools_skill_set_state_bullet_names_responsible_id_side_effect():
    skill = _collapsed(
        (ROOT / "agent" / "skills" / "assistant" / "tools.md").read_text(encoding="utf-8")
    )
    assert "when it is unassigned" in skill
    assert "setting `responsible_id` to the acting operator" in skill
    assert (
        "clears `responsible_id` only when it equals the acting operator's own assignment"
        in skill
    )

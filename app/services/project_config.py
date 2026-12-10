"""Assistant configuration that survives on a project row: the two tool ceilings.

A project is a name plus a folder: its ``instructions`` and ``skills`` are no longer
read on the assistant path, because persona, prompts and skills belong to the agent
itself. What survives from the old project configuration is the inherited
``tool_policy``, at two levels (project and thread), and it may only subtract tools.

Both ceilings exist because retiring either one would broaden what a thread can do —
the project ceiling can remove an opt-in tool exactly like the thread ceiling can.
They intersect with the role allowlist, never replace it, and an unreadable ceiling
refuses the affected run instead of falling back to the full role set.
"""

from dataclasses import dataclass
import logging

from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.chat.assistant.tools.registry import TOOL_REGISTRY, is_tool_allowed_for_role
from app.chat.assistant.state import merge_assistant_state
from app.models import Project, UserRole
from app.services.prompts import load_assistant_config
from app.services.skills import SkillDefinition, global_skill_index

logger = logging.getLogger(__name__)

CEILING_KEY = "tool_policy"


class ToolCeilingUnreadable(RuntimeError):
    """A tool ceiling is present but cannot be read, so the run is refused (S12)."""


def _default_opt_in_tools() -> list[str]:
    """Every opt-in tool starts enabled by default (owner decision D1)."""
    return [name for name, tool in TOOL_REGISTRY.items() if tool.tier == "opt_in"]


class ToolPolicy(BaseModel):
    # Unknown keys make a stored policy unreadable instead of silently permissive:
    # a ceiling we cannot interpret must refuse the run, never grant the full set.
    model_config = ConfigDict(extra="forbid")

    opt_in_enabled: list[str] = Field(default_factory=_default_opt_in_tools)

    @field_validator("opt_in_enabled")
    @classmethod
    def validate_tool_names(cls, names: list[str]) -> list[str]:
        unknown = sorted(set(names) - TOOL_REGISTRY.keys())
        if unknown:
            raise ValueError(f"Unknown tool name(s): {', '.join(unknown)}")
        return names


class ProjectSkill(BaseModel):
    name: str
    description: str
    body: str

    @field_validator("name", "description", "body")
    @classmethod
    def validate_non_empty(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("Project skill fields must not be empty")
        return value


class ProjectConfig(BaseModel):
    instructions: str = ""
    tool_policy: ToolPolicy = ToolPolicy()
    skills: list[ProjectSkill] = []

    @field_validator("skills")
    @classmethod
    def validate_unique_skill_names(cls, skills: list[ProjectSkill]) -> list[ProjectSkill]:
        names = [skill.name for skill in skills]
        if len(names) != len(set(names)):
            raise ValueError("Duplicate project skill name")
        return skills


class ProjectConfigUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    instructions: str | None = None
    tool_policy: ToolPolicy | None = None
    skills: list[ProjectSkill] | None = None


def set_project_config(session, project: Project, update: ProjectConfigUpdate) -> ProjectConfig:
    merged = ProjectConfig.model_validate(project.config or {}).model_dump()
    for field, value in update.model_dump(exclude_unset=True).items():
        if value is not None:
            merged[field] = value
    validated = ProjectConfig.model_validate(merged)
    project.config = validated.model_dump()
    session.flush()
    return validated


@dataclass(frozen=True)
class EffectiveConfig:
    project_id: int | None
    instructions: str
    tools_whitelist: tuple[str, ...]
    skills_index: tuple[SkillDefinition, ...]


def thread_project(session: Session, thread) -> Project | None:
    """The owner-scoped project row this thread belongs to, if it has a folder.

    ``default`` is the legacy business namespace and has no project row; a slug is
    resolved against the thread owner, never across owners.
    """
    from app.services.projects import normalize_slug

    proyecto = thread.proyecto
    if not proyecto or normalize_slug(proyecto) == "default":
        return None
    owner_filter = Project.owner_id.is_(None) if thread.user_id is None else Project.owner_id == thread.user_id
    return session.scalar(select(Project).where(Project.slug == normalize_slug(proyecto), owner_filter))


def _ceiling_unreadable(level: str, subject: str, detail: object) -> ToolCeilingUnreadable:
    logger.error(
        "Refusing to resolve assistant tools: unreadable %s tool ceiling for %s (%s)",
        level, subject, detail,
    )
    return ToolCeilingUnreadable(f"{level} tool ceiling is unreadable for {subject}")


def read_tool_ceiling(container: object, *, level: str, subject: str) -> frozenset[str] | None:
    """Read one inherited ceiling, or ``None`` when the key is absent (S12).

    Absent and unreadable are deliberately different outcomes: absent means there is
    no restriction to apply, while unreadable refuses the run. Falling back to the
    role's full set would restore exactly the tools the ceiling was removing.

    A ceiling is read structurally, not through ``ToolPolicy``: the shape must be
    interpretable (an object, a list of names, no unknown key) but a name the registry
    no longer has is simply a restriction that constrains nothing. Retiring a tool —
    `skill.propose` in S15 — must never turn every stored ceiling that mentioned it
    into a corrupt one and refuse those threads.
    """
    if container is None:
        return None
    if not isinstance(container, dict):
        raise _ceiling_unreadable(level, subject, f"expected an object, got {type(container).__name__}")
    if CEILING_KEY not in container:
        return None
    raw = container[CEILING_KEY]
    if not isinstance(raw, dict):
        raise _ceiling_unreadable(level, subject, f"expected an object, got {type(raw).__name__}")
    unknown_keys = sorted(set(raw) - {"opt_in_enabled"})
    if unknown_keys:
        raise _ceiling_unreadable(level, subject, f"unknown key(s): {', '.join(unknown_keys)}")
    if "opt_in_enabled" not in raw:
        # A policy object without the key keeps today's full opt-in set: it removes nothing.
        return frozenset(_default_opt_in_tools())
    names = raw["opt_in_enabled"]
    if not isinstance(names, list) or not all(isinstance(name, str) for name in names):
        raise _ceiling_unreadable(level, subject, "opt_in_enabled must be a list of tool names")
    return frozenset(name for name in names if name in TOOL_REGISTRY)


def resolve_effective_config(session, thread, role: UserRole | str) -> EffectiveConfig:
    """Resolve both inherited ceilings against the agent catalog and the role (S3, S12).

    The effective set is ``role allowlist ∩ project ceiling ∩ thread ceiling``. Default
    tier tools are governed by the role alone; the ceilings select opt-in tools, so an
    empty ceiling excludes every opt-in tool and still leaves the role's defaults.
    Instructions and project skills are intentionally not part of this result (S1).
    """
    role_value = role.value if isinstance(role, UserRole) else role
    project = thread_project(session, thread)
    project_id = None if project is None else project.id
    ceilings = (
        read_tool_ceiling(
            None if project is None else project.config,
            level="project", subject=f"project:{project_id}",
        ),
        read_tool_ceiling(
            thread.assistant_state,
            level="thread", subject=f"thread:{getattr(thread, 'id', None)}",
        ),
    )

    enabled_opt_in = set(_default_opt_in_tools())
    for ceiling in ceilings:
        if ceiling is not None:
            enabled_opt_in &= ceiling

    # The role selects the agent (S2, S9): its tools and skills are the base, and no
    # project can widen them.
    agent_config = load_assistant_config(role=role_value)
    tools = tuple(
        name
        for name in agent_config.tools_whitelist
        if is_tool_allowed_for_role(name, role_value)
        and (TOOL_REGISTRY[name].tier == "default" or name in enabled_opt_in)
    )
    return EffectiveConfig(
        project_id=project_id,
        instructions="",
        tools_whitelist=tools,
        skills_index=global_skill_index(agent_config),
    )


def available_opt_in_tools(role: UserRole | str) -> list[str]:
    """List globally enabled opt-in tools that this role is authorized to execute."""
    role_value = role.value if isinstance(role, UserRole) else role
    return [
        name for name in load_assistant_config(role=role_value).tools_whitelist
        if TOOL_REGISTRY[name].tier == "opt_in" and is_tool_allowed_for_role(name, role_value)
    ]


def thread_tool_policy(session, thread, role: UserRole | str) -> dict:
    """Return this thread's selected opt-in tools and its role-available choices."""
    available = available_opt_in_tools(role)
    effective = resolve_effective_config(session, thread, role)
    enabled = [
        name for name in effective.tools_whitelist
        if TOOL_REGISTRY[name].tier == "opt_in" and name in available
    ]
    return {
        "available": available,
        "opt_in_enabled": enabled,
        "inherited": "tool_policy" not in (thread.assistant_state or {}),
    }


def set_thread_tool_policy(thread, names: list[str], role: UserRole | str) -> None:
    """Set a validated per-thread full replacement of project opt-in selection."""
    policy = ToolPolicy(opt_in_enabled=names)
    allowed = set(available_opt_in_tools(role))
    denied = sorted(set(policy.opt_in_enabled) - allowed)
    if denied:
        raise ValueError(f"Tool(s) are not available for this role: {', '.join(denied)}")
    thread.assistant_state = merge_assistant_state(
        thread.assistant_state or {}, {"tool_policy": policy.model_dump()}
    )


def reset_thread_tool_policy(thread) -> None:
    """Remove the thread override so it inherits the project selection again."""
    state = dict(thread.assistant_state or {})
    state.pop("tool_policy", None)
    thread.assistant_state = state

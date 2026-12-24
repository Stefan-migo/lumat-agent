"""Code-defined automation recipe catalog and rule compilation."""

from dataclasses import dataclass, field
import re
from typing import Any

from app.services.automation import ALLOWED_CHANNELS, ALLOWED_EVENTS, MAX_AUTHORING_COOLDOWN_SECONDS
from app.services.notification_recipients import CATEGORY_OPERATIONAL

_TIME_RE = re.compile(r"^(?:[01]\d|2[0-3]):[0-5]\d$")
_EMAIL_LOCAL_RE = re.compile(r"^[a-z0-9!#$%&'*+/=?^_`{|}~-]+(?:\.[a-z0-9!#$%&'*+/=?^_`{|}~-]+)*$")
_EMAIL_DOMAIN_LABEL_RE = re.compile(r"^[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?$")
_EMAIL_TLD_RE = re.compile(r"^(?:[a-z]{2,}|xn--[a-z0-9](?:[a-z0-9-]{0,57}[a-z0-9])?)$")
_PHONE_ALLOWED_RE = re.compile(r"^\+?[0-9\s-]+$")

WHATSAPP_RECIPIENTS_KEY = "recipient_whatsapps"
EMAIL_RECIPIENTS_KEY = "recipient_emails"
RECIPIENT_SOURCE_KEY = "recipient_source"
RECIPIENT_CATEGORY_KEY = "recipient_category"
RECIPIENT_SOURCE_OWN = "own"
RECIPIENT_SOURCE_GLOBAL = "global"
RECIPIENT_PARAMETER_TYPES = {"whatsapp_recipients", "email_recipients"}
GLOBAL_RECIPIENT_PARAMETER_TYPES = {"recipient_source", "recipient_category"}
SEND_MODALITY_KEY = "send_modality"
CHANNELS_KEY = "channels"
PRIMARY_CHANNEL_KEY = "primary_channel"
MULTICHANNEL_KEYS = {SEND_MODALITY_KEY, CHANNELS_KEY, PRIMARY_CHANNEL_KEY}
RECIPIENT_ALTERNATES_KEY = "recipient_alternates"
EMAIL_BACKUP_KEY = "email_backup"
CUSTOMER_EMAIL_BACKUP_RECIPES = frozenset(
    {
        "appointment_confirmation",
        "appointment_cancellation",
        "appointment_reminder",
    }
)
SEND_MODALITY_SINGLE = "single"
SEND_MODALITY_SIMULTANEOUS = "simultaneous"
SEND_MODALITY_FALLBACK = "fallback"
SEND_MODALITIES = {
    SEND_MODALITY_SINGLE,
    SEND_MODALITY_SIMULTANEOUS,
    SEND_MODALITY_FALLBACK,
}


def uses_multichannel_configuration(parameters: dict | None) -> bool:
    """True when the installation uses the explicit multi-channel shape."""
    values = parameters or {}
    return any(key in values for key in MULTICHANNEL_KEYS)


def parameters_send_modality(parameters: dict | None) -> str:
    values = parameters or {}
    if uses_multichannel_configuration(values):
        modality = values.get(SEND_MODALITY_KEY)
        if modality in SEND_MODALITIES:
            return modality
    return SEND_MODALITY_SINGLE


def configured_channels(parameters: dict | None) -> list[str]:
    """Every enabled channel configured on the installation, in order."""
    values = parameters or {}
    if uses_multichannel_configuration(values):
        channels = values.get(CHANNELS_KEY)
        if isinstance(channels, list):
            return [channel for channel in channels if isinstance(channel, str)]
        channel = values.get("channel")
        return [channel] if isinstance(channel, str) else []
    channel = values.get("channel")
    return [channel] if isinstance(channel, str) else []


def recipe_rule_channel(parameters: dict | None) -> str | None:
    """Channel stored on the legacy single-channel rule row.

    For fallback this is the primary channel; for simultaneous/single it is the
    first enabled channel. Legacy rows keep their existing `channel` value.
    """
    values = parameters or {}
    channels = configured_channels(values)
    if uses_multichannel_configuration(values):
        if parameters_send_modality(values) == SEND_MODALITY_FALLBACK:
            primary = values.get(PRIMARY_CHANNEL_KEY)
            if isinstance(primary, str) and primary in channels:
                return primary
        return channels[0] if channels else None
    channel = values.get("channel")
    return channel if isinstance(channel, str) else None


def active_channels(parameters: dict | None, *, fallback_channel: str | None = None) -> list[str]:
    """Channels enqueued by the T6 engine for this installation configuration.

    Legacy/single and simultaneous deliver on every configured channel;
    fallback stores both channels but enqueues only the primary channel until
    the T7 activation rules arrive.
    """
    values = parameters or {}
    channels = configured_channels(values)
    if not channels:
        if isinstance(fallback_channel, str) and fallback_channel:
            return [fallback_channel]
        return []
    if parameters_send_modality(values) == SEND_MODALITY_FALLBACK:
        primary = values.get(PRIMARY_CHANNEL_KEY)
        if isinstance(primary, str) and primary in channels:
            return [primary]
        return [channels[0]]
    return channels


def primary_channel_for_parameters(parameters: dict | None) -> str | None:
    if parameters_send_modality(parameters) == SEND_MODALITY_FALLBACK:
        return recipe_rule_channel(parameters)
    return None


def _latest_whatsapp_template(session, event: str):
    from sqlalchemy import select

    from app.models import NotificationTemplateVersion

    return session.scalar(
        select(NotificationTemplateVersion)
        .where(
            NotificationTemplateVersion.event == event,
            NotificationTemplateVersion.channel == "whatsapp",
            NotificationTemplateVersion.locale == "es",
        )
        .order_by(NotificationTemplateVersion.version.desc())
        .limit(1)
    )


def whatsapp_template_requirement_error(session, recipe: "RecipeDefinition") -> str | None:
    """S23: WhatsApp availability depends on an approved Meta template; email does not."""
    if recipe.template_event is None:
        return None
    template = _latest_whatsapp_template(session, recipe.template_event)
    if template is None:
        return (
            f"channel whatsapp requires an approved Meta template for {recipe.template_event}"
        )
    if not template.approved:
        return (
            f"channel whatsapp requires an approved Meta template for {recipe.template_event}"
        )
    return None


def validate_channel_requirements(session, recipe: "RecipeDefinition", parameters: dict) -> None:
    """Validate each explicitly configured channel against its own requirement.

    Applied to the new multi-channel configuration shape. Legacy single-channel
    installations keep their historical validation and delivery policy.
    """
    if not uses_multichannel_configuration(parameters):
        return
    for channel in configured_channels(parameters):
        if channel == "whatsapp":
            error = whatsapp_template_requirement_error(session, recipe)
            if error is not None:
                raise ValueError(error)


def available_channels(session, recipe: "RecipeDefinition") -> set[str]:
    """Channels the recipe catalog may offer for this session's configuration."""
    available: set[str] = set()
    for channel in recipe.channel_allowed:
        if channel not in ALLOWED_CHANNELS:
            continue
        if channel == "whatsapp" and whatsapp_template_requirement_error(session, recipe) is not None:
            continue
        available.add(channel)
    return available


def recipient_source_and_category(parameters: dict | None) -> tuple[str, str | None]:
    """Return the stored recipient mode; absent fields mean own recipients."""
    values = parameters or {}
    source = values.get(RECIPIENT_SOURCE_KEY)
    category = values.get(RECIPIENT_CATEGORY_KEY)
    if source == RECIPIENT_SOURCE_GLOBAL and isinstance(category, str) and category:
        return RECIPIENT_SOURCE_GLOBAL, category
    return RECIPIENT_SOURCE_OWN, None


def recipient_parameter_key(channel: str | None) -> str | None:
    if channel == "whatsapp":
        return WHATSAPP_RECIPIENTS_KEY
    if channel == "email":
        return EMAIL_RECIPIENTS_KEY
    return None


def _normalize_phone(value: object, *, key: str, index: int) -> str:
    if not isinstance(value, str):
        raise ValueError(f"parameter {key} must contain phone number strings")
    raw = value.strip()
    if not raw or not _PHONE_ALLOWED_RE.fullmatch(raw):
        raise ValueError(f"parameter {key}[{index}] is not a valid phone number")
    compact = re.sub(r"[\s-]", "", raw)
    if compact.startswith("+"):
        digits = compact[1:]
        if not digits.isdigit() or not 8 <= len(digits) <= 15:
            raise ValueError(f"parameter {key}[{index}] is not a valid phone number")
        if digits.startswith("569") and len(digits) != 11:
            # Chilean mobiles are +56 9 XXXXXXXX; a +569 prefix with any other
            # length is a malformed Chilean number, not another country.
            raise ValueError(f"parameter {key}[{index}] is not a valid phone number")
        return "+" + digits
    if not compact.isdigit():
        raise ValueError(f"parameter {key}[{index}] is not a valid phone number")
    if len(compact) == 9 and compact.startswith("9"):
        return "+56" + compact
    if len(compact) == 11 and compact.startswith("569"):
        return "+" + compact
    raise ValueError(f"parameter {key}[{index}] is not a valid phone number")


def _is_valid_email(value: str) -> bool:
    if not value or len(value) > 254 or value.count("@") != 1:
        return False
    local, domain = value.split("@")
    if not 1 <= len(local) <= 64 or not _EMAIL_LOCAL_RE.fullmatch(local):
        return False
    if not 1 <= len(domain) <= 253:
        return False
    labels = domain.split(".")
    if len(labels) < 2:
        return False
    if any(len(label) > 63 or not _EMAIL_DOMAIN_LABEL_RE.fullmatch(label) for label in labels):
        return False
    return bool(_EMAIL_TLD_RE.fullmatch(labels[-1]))


def _normalize_email(value: object, *, key: str, index: int) -> str:
    if not isinstance(value, str):
        raise ValueError(f"parameter {key} must contain email address strings")
    normalized = value.strip().lower()
    if not _is_valid_email(normalized):
        raise ValueError(f"parameter {key}[{index}] is not a valid email address")
    return normalized


def normalize_recipient_alternates(
    values: object, *, primary_channel: str, secondary_channel: str
) -> list[dict[str, str]]:
    """Validate and normalize explicit per-person primary -> secondary pairs."""
    if not isinstance(values, list):
        raise ValueError(f"parameter {RECIPIENT_ALTERNATES_KEY} must be a list")
    normalize_primary = _normalize_phone if primary_channel == "whatsapp" else _normalize_email
    normalize_secondary = (
        _normalize_phone if secondary_channel == "whatsapp" else _normalize_email
    )
    result: list[dict[str, str]] = []
    seen: set[str] = set()
    for index, entry in enumerate(values):
        if not isinstance(entry, dict) or set(entry) != {"primary", "alternate"}:
            raise ValueError(
                f"parameter {RECIPIENT_ALTERNATES_KEY}[{index}] must contain primary and alternate"
            )
        try:
            primary = normalize_primary(
                entry["primary"], key=RECIPIENT_ALTERNATES_KEY, index=index
            )
        except ValueError as error:
            raise ValueError(
                f"parameter {RECIPIENT_ALTERNATES_KEY}[{index}].primary is not a valid "
                f"{primary_channel} contact"
            ) from error
        try:
            alternate = normalize_secondary(
                entry["alternate"], key=RECIPIENT_ALTERNATES_KEY, index=index
            )
        except ValueError as error:
            raise ValueError(
                f"parameter {RECIPIENT_ALTERNATES_KEY}[{index}].alternate is not a valid "
                f"{secondary_channel} contact"
            ) from error
        if primary in seen:
            raise ValueError(
                f"parameter {RECIPIENT_ALTERNATES_KEY}[{index}] duplicates primary {primary}"
            )
        seen.add(primary)
        result.append({"primary": primary, "alternate": alternate})
    return result


def normalize_recipient_list(channel: str | None, values: object) -> list[str]:
    """Validate, normalize and dedupe the recipient list for a channel."""
    key = recipient_parameter_key(channel)
    if key is None:
        raise ValueError("unsupported channel")
    if not isinstance(values, list):
        raise ValueError(f"parameter {key} must be a list")
    if not values:
        raise ValueError(f"parameter {key} requires at least one recipient")
    normalize = _normalize_phone if channel == "whatsapp" else _normalize_email
    result: list[str] = []
    seen: set[str] = set()
    for index, entry in enumerate(values):
        normalized = normalize(entry, key=key, index=index)
        if normalized not in seen:
            seen.add(normalized)
            result.append(normalized)
    return result


@dataclass(frozen=True)
class RecipeParameter:
    key: str
    label: str
    type: str
    required: bool
    default: Any = None


@dataclass(frozen=True)
class RecipeDefinition:
    recipe_id: str
    name: str
    description: str
    category: str
    trigger_kind: str
    event_type: str | None
    channel_allowed: frozenset[str]
    parameters: tuple[RecipeParameter, ...]
    cooldown_seconds: int = 0
    cooldown_scope: str = "source_entity"
    recipient_target: str = "customer"
    global_recipient_categories: frozenset[str] = frozenset()
    content: str = ""
    conditions: dict = field(default_factory=dict)
    template_event: str | None = None
    delay_seconds: int = 0
    email_backup_allowed: bool = False

    def validate_parameters(self, values: dict, *, require_recipients: bool = True) -> dict:
        if not isinstance(values, dict):
            raise ValueError("parameters must be an object")
        specs = {parameter.key: parameter for parameter in self.parameters}
        multichannel = any(key in values for key in MULTICHANNEL_KEYS)
        backup_enabled = EMAIL_BACKUP_KEY in values
        if backup_enabled:
            if self.recipient_target != "customer" or not self.email_backup_allowed:
                raise ValueError(
                    "parameter email_backup is only allowed for customer confirmation, "
                    "cancellation and reminder recipes"
                )
            if not isinstance(values.get(EMAIL_BACKUP_KEY), bool):
                raise ValueError("parameter email_backup must be a boolean")
        if multichannel:
            if self.recipient_target != "admin" or not {"whatsapp", "email"}.issubset(
                self.channel_allowed
            ):
                raise ValueError(
                    "multi-channel configuration is only allowed for admin-targeted "
                    "recipes supporting WhatsApp and email channels"
                )
            allowed_keys = specs.keys() | MULTICHANNEL_KEYS | {RECIPIENT_ALTERNATES_KEY}
        else:
            allowed_keys = specs.keys() | ({EMAIL_BACKUP_KEY} if backup_enabled else set())
        unknown = values.keys() - allowed_keys
        if unknown:
            raise ValueError(f"unknown parameter: {sorted(unknown)[0]}")
        result: dict = {}
        recipient_keys = {
            parameter.key
            for parameter in self.parameters
            if parameter.type in RECIPIENT_PARAMETER_TYPES
        }
        global_keys = {
            parameter.key
            for parameter in self.parameters
            if parameter.type in GLOBAL_RECIPIENT_PARAMETER_TYPES
        }
        source_present = RECIPIENT_SOURCE_KEY in values
        source = values.get(RECIPIENT_SOURCE_KEY, RECIPIENT_SOURCE_OWN)
        category_present = RECIPIENT_CATEGORY_KEY in values
        category = values.get(RECIPIENT_CATEGORY_KEY)
        if global_keys and self.recipient_target != "admin":
            raise ValueError("global notification recipients are only allowed for admin-targeted recipes")
        if source_present and source not in {RECIPIENT_SOURCE_OWN, RECIPIENT_SOURCE_GLOBAL}:
            raise ValueError(
                f"parameter {RECIPIENT_SOURCE_KEY} must be '{RECIPIENT_SOURCE_OWN}' or '{RECIPIENT_SOURCE_GLOBAL}'"
            )
        if source != RECIPIENT_SOURCE_GLOBAL and category_present:
            raise ValueError(
                f"parameter {RECIPIENT_CATEGORY_KEY} requires {RECIPIENT_SOURCE_KEY} '{RECIPIENT_SOURCE_GLOBAL}'"
            )
        if source == RECIPIENT_SOURCE_GLOBAL:
            if self.recipient_target != "admin":
                raise ValueError("global notification recipients are only allowed for admin-targeted recipes")
            if not category_present or not isinstance(category, str) or not category:
                raise ValueError(
                    f"parameter {RECIPIENT_CATEGORY_KEY} is required when {RECIPIENT_SOURCE_KEY} is '{RECIPIENT_SOURCE_GLOBAL}'"
                )
            if category not in self.global_recipient_categories:
                allowed = sorted(self.global_recipient_categories)
                raise ValueError(
                    f"parameter {RECIPIENT_CATEGORY_KEY} must be one of {allowed} for this recipe"
                )
            if any(key in values for key in recipient_keys):
                raise ValueError(
                    "recipient lists are not allowed when recipient_source is 'global'"
                )

        if multichannel:
            raw_channels = values.get(CHANNELS_KEY)
            if raw_channels is not None:
                if not isinstance(raw_channels, list) or not raw_channels:
                    raise ValueError("parameter channels must be a non-empty list")
                channels: list[str] = []
                seen_channels: set[str] = set()
                for index, channel in enumerate(raw_channels):
                    if (
                        not isinstance(channel, str)
                        or channel not in self.channel_allowed
                        or channel not in ALLOWED_CHANNELS
                    ):
                        raise ValueError(
                            f"parameter channels[{index}] contains an unsupported channel for this recipe"
                        )
                    if channel not in seen_channels:
                        seen_channels.add(channel)
                        channels.append(channel)
            else:
                channel_value = values.get("channel")
                if channel_value is None:
                    raise ValueError("parameter channels is required")
                if (
                    not isinstance(channel_value, str)
                    or channel_value not in self.channel_allowed
                    or channel_value not in ALLOWED_CHANNELS
                ):
                    raise ValueError("unsupported channel for parameter channel")
                channels = [channel_value]
            if "channel" in values:
                channel_value = values["channel"]
                if (
                    not isinstance(channel_value, str)
                    or channel_value not in self.channel_allowed
                    or channel_value not in ALLOWED_CHANNELS
                ):
                    raise ValueError("unsupported channel for parameter channel")
                if channel_value not in channels:
                    raise ValueError("parameter channel must be one of the enabled channels")
            modality = values.get(SEND_MODALITY_KEY)
            if modality is None:
                modality = (
                    SEND_MODALITY_SIMULTANEOUS
                    if len(channels) > 1
                    else SEND_MODALITY_SINGLE
                )
            if modality not in SEND_MODALITIES:
                raise ValueError(
                    "parameter send_modality must be 'single', 'simultaneous' or 'fallback'"
                )
            if modality == SEND_MODALITY_SINGLE and len(channels) != 1:
                raise ValueError(
                    "parameter send_modality 'single' requires exactly one enabled channel"
                )
            primary: str | None = None
            if modality == SEND_MODALITY_FALLBACK:
                if len(channels) != 2:
                    raise ValueError(
                        "parameter send_modality 'fallback' requires a primary and a secondary channel"
                    )
                primary = values.get(PRIMARY_CHANNEL_KEY)
                if primary is None and "channel" in values:
                    primary = values.get("channel")
                if not isinstance(primary, str) or primary not in channels:
                    raise ValueError(
                        "parameter primary_channel must be one of the enabled channels when send_modality is 'fallback'"
                    )
            elif PRIMARY_CHANNEL_KEY in values:
                raise ValueError(
                    "parameter primary_channel is only allowed when send_modality is 'fallback'"
                )
            if RECIPIENT_ALTERNATES_KEY in values and modality != SEND_MODALITY_FALLBACK:
                raise ValueError(
                    "parameter recipient_alternates is only allowed when send_modality is 'fallback'"
                )
            result[SEND_MODALITY_KEY] = modality
            result[CHANNELS_KEY] = channels
            if primary is not None:
                result[PRIMARY_CHANNEL_KEY] = primary
            if RECIPIENT_ALTERNATES_KEY in values:
                secondary = next(
                    channel for channel in channels if channel != primary
                )
                result[RECIPIENT_ALTERNATES_KEY] = normalize_recipient_alternates(
                    values[RECIPIENT_ALTERNATES_KEY],
                    primary_channel=primary,
                    secondary_channel=secondary,
                )
            if source_present:
                result[RECIPIENT_SOURCE_KEY] = values[RECIPIENT_SOURCE_KEY]
            if category_present:
                result[RECIPIENT_CATEGORY_KEY] = values[RECIPIENT_CATEGORY_KEY]
            if source != RECIPIENT_SOURCE_GLOBAL:
                channel_by_recipient_key = {
                    WHATSAPP_RECIPIENTS_KEY: "whatsapp",
                    EMAIL_RECIPIENTS_KEY: "email",
                }
                for key in sorted(recipient_keys):
                    key_channel = channel_by_recipient_key.get(key)
                    if key_channel not in channels:
                        if key in values:
                            raise ValueError(
                                f"parameter {key} is not allowed for enabled channels"
                            )
                        continue
                    if key in values:
                        result[key] = normalize_recipient_list(key_channel, values[key])
                    elif require_recipients:
                        raise ValueError(
                            f"parameter {key} is required for channel {key_channel}"
                        )
            for key, parameter in specs.items():
                if (
                    key == "channel"
                    or key in recipient_keys
                    or key in global_keys
                ):
                    continue
                if key in values:
                    value = values[key]
                elif parameter.required and parameter.default is None:
                    raise ValueError(f"parameter {key} is required")
                else:
                    value = parameter.default
                self._validate_parameter_value(key, parameter, value)
                result[key] = value
            return result

        for key, parameter in specs.items():
            if key in values:
                value = values[key]
            elif parameter.required and parameter.default is None:
                raise ValueError(f"parameter {key} is required")
            else:
                value = parameter.default
            if parameter.type in RECIPIENT_PARAMETER_TYPES:
                if key not in values:
                    continue
                expected_channel = "whatsapp" if parameter.type == "whatsapp_recipients" else "email"
                result[key] = normalize_recipient_list(expected_channel, value)
                continue
            if parameter.type in GLOBAL_RECIPIENT_PARAMETER_TYPES:
                if key not in values:
                    continue
                result[key] = value
                continue
            if parameter.type == "channel":
                if not isinstance(value, str) or value not in self.channel_allowed or value not in ALLOWED_CHANNELS:
                    raise ValueError(f"unsupported channel for parameter {key}")
            elif parameter.type == "string" and value is not None and not isinstance(value, str):
                raise ValueError(f"parameter {key} must be a string")
            elif parameter.type == "number" and (isinstance(value, bool) or not isinstance(value, int) or value <= 0):
                raise ValueError(f"parameter {key} must be a positive integer")
            elif parameter.type == "time":
                if not isinstance(value, str) or not _TIME_RE.fullmatch(value):
                    raise ValueError(f"parameter {key} must be a HH:MM time")
            elif parameter.type == "weekday":
                if isinstance(value, bool) or not isinstance(value, int) or not 1 <= value <= 7:
                    raise ValueError(f"parameter {key} must be a weekday 1-7")
            result[key] = value
        if recipient_keys or self.recipient_target == "admin":
            channel = result.get("channel")
            active_key = recipient_parameter_key(channel)
            if source != RECIPIENT_SOURCE_GLOBAL:
                for key in sorted(recipient_keys - ({active_key} if active_key else set())):
                    if key in values:
                        raise ValueError(f"parameter {key} is not allowed for channel {channel}")
                if active_key is not None and active_key not in result and require_recipients:
                    raise ValueError(f"parameter {active_key} is required for channel {channel}")
        if backup_enabled:
            result[EMAIL_BACKUP_KEY] = values[EMAIL_BACKUP_KEY]
        return result

    @staticmethod
    def _validate_parameter_value(key: str, parameter: RecipeParameter, value) -> None:
        if parameter.type == "string" and value is not None and not isinstance(value, str):
            raise ValueError(f"parameter {key} must be a string")
        if parameter.type == "number" and (
            isinstance(value, bool) or not isinstance(value, int) or value <= 0
        ):
            raise ValueError(f"parameter {key} must be a positive integer")
        if parameter.type == "time":
            if not isinstance(value, str) or not _TIME_RE.fullmatch(value):
                raise ValueError(f"parameter {key} must be a HH:MM time")
        if parameter.type == "weekday":
            if isinstance(value, bool) or not isinstance(value, int) or not 1 <= value <= 7:
                raise ValueError(f"parameter {key} must be a weekday 1-7")

    def compile_rule_fields(self, parameters: dict) -> dict:
        if self.trigger_kind not in {"event", "offset", "schedule"} or self.event_type not in ALLOWED_EVENTS:
            raise ValueError("recipe event is not supported")
        values = self.validate_parameters(parameters)
        if self.recipient_target not in {"customer", "admin"}:
            raise ValueError("unsupported recipient target")
        if self.cooldown_scope not in {"source_entity", "customer"}:
            raise ValueError("unsupported cooldown scope")
        channel = recipe_rule_channel(values)
        if channel is None:
            raise ValueError("recipe has no channel parameter")
        fields = {
            "event_type": self.event_type,
            "conditions": dict(self.conditions),
            "channel": channel,
            # The legacy automation_rules column and its CHECK constraint are
            # bounded to MAX_AUTHORING_COOLDOWN_SECONDS. Longer customer-scoped
            # policies (review: 90 days) resolve their effective window from
            # the recipe at evaluation time.
            "cooldown_seconds": min(self.cooldown_seconds, MAX_AUTHORING_COOLDOWN_SECONDS),
            "recipient_target": self.recipient_target,
            "content": self.content,
        }
        if fields["channel"] not in ALLOWED_CHANNELS:
            raise ValueError("unsupported channel")
        return fields


_EVENT_CHANNEL = (RecipeParameter("channel", "Canal", "channel", True),)
_RECIPIENT_PARAMETERS = (
    RecipeParameter(WHATSAPP_RECIPIENTS_KEY, "Teléfonos de WhatsApp", "whatsapp_recipients", False),
    RecipeParameter(EMAIL_RECIPIENTS_KEY, "Correos electrónicos", "email_recipients", False),
)
_GLOBAL_RECIPIENT_PARAMETERS = (
    RecipeParameter(RECIPIENT_SOURCE_KEY, "Origen de destinatarios", "recipient_source", False, RECIPIENT_SOURCE_OWN),
    RecipeParameter(RECIPIENT_CATEGORY_KEY, "Categoría de destinatarios globales", "recipient_category", False),
)


def _parameters_for(
    recipient_target: str,
    *extra: RecipeParameter,
    global_recipient_categories: frozenset[str] = frozenset(),
) -> tuple[RecipeParameter, ...]:
    recipient_parameters = _RECIPIENT_PARAMETERS if recipient_target == "admin" else ()
    global_parameters = (
        _GLOBAL_RECIPIENT_PARAMETERS
        if recipient_target == "admin" and global_recipient_categories
        else ()
    )
    return (*_EVENT_CHANNEL, *extra, *recipient_parameters, *global_parameters)


def _event_recipe(
    recipe_id: str,
    name: str,
    category: str,
    event_type: str,
    recipient_target: str,
    channel_allowed: frozenset[str],
    description: str,
    content: str,
    *,
    cooldown_seconds: int,
    cooldown_scope: str = "source_entity",
    conditions: dict | None = None,
    template_event: str | None = None,
    global_recipient_categories: frozenset[str] = frozenset(),
    email_backup_allowed: bool = False,
) -> RecipeDefinition:
    return RecipeDefinition(
        recipe_id=recipe_id,
        name=name,
        description=description,
        category=category,
        trigger_kind="event",
        event_type=event_type,
        channel_allowed=channel_allowed,
        parameters=_parameters_for(
            recipient_target,
            global_recipient_categories=global_recipient_categories,
        ),
        cooldown_seconds=cooldown_seconds,
        cooldown_scope=cooldown_scope,
        recipient_target=recipient_target,
        global_recipient_categories=global_recipient_categories,
        content=content,
        conditions=conditions or {},
        template_event=template_event,
        email_backup_allowed=email_backup_allowed,
    )


def _offset_recipe(
    recipe_id: str,
    name: str,
    category: str,
    trigger_event: str,
    recipient_target: str,
    channel_allowed: frozenset[str],
    description: str,
    content: str,
    offset_parameter: RecipeParameter,
    *,
    cooldown_seconds: int,
    cooldown_scope: str = "source_entity",
    template_event: str | None = None,
    global_recipient_categories: frozenset[str] = frozenset(),
) -> RecipeDefinition:
    return RecipeDefinition(
        recipe_id=recipe_id,
        name=name,
        description=description,
        category=category,
        trigger_kind="offset",
        event_type=trigger_event,
        channel_allowed=channel_allowed,
        parameters=_parameters_for(
            recipient_target,
            offset_parameter,
            global_recipient_categories=global_recipient_categories,
        ),
        cooldown_seconds=cooldown_seconds,
        cooldown_scope=cooldown_scope,
        recipient_target=recipient_target,
        global_recipient_categories=global_recipient_categories,
        content=content,
        template_event=template_event,
    )


def _schedule_recipe(
    recipe_id: str,
    name: str,
    category: str,
    trigger_event: str,
    description: str,
    content: str,
    schedule_parameters: tuple[RecipeParameter, ...],
    *,
    cooldown_seconds: int,
    cooldown_scope: str = "source_entity",
    global_recipient_categories: frozenset[str] = frozenset(),
) -> RecipeDefinition:
    return RecipeDefinition(
        recipe_id=recipe_id,
        name=name,
        description=description,
        category=category,
        trigger_kind="schedule",
        event_type=trigger_event,
        channel_allowed=frozenset({"whatsapp", "email"}),
        parameters=_parameters_for(
            "admin",
            *schedule_parameters,
            global_recipient_categories=global_recipient_categories,
        ),
        cooldown_seconds=cooldown_seconds,
        cooldown_scope=cooldown_scope,
        recipient_target="admin",
        global_recipient_categories=global_recipient_categories,
        content=content,
    )


RECIPES: dict[str, RecipeDefinition] = {
    recipe.recipe_id: recipe
    for recipe in (
        _event_recipe(
            "appointment_confirmation", "Confirmación de reserva", "reservas",
            "appointment.booked", "customer", frozenset({"whatsapp"}),
            "Envía un mensaje automático al confirmar una reserva.",
            "Tu visita en Lumat quedó registrada. Te esperamos.",
            cooldown_seconds=0,
            cooldown_scope="source_entity",
            conditions={"origin": "panel"},
            template_event="appointment.confirmation",
            email_backup_allowed=True,
        ),
        _event_recipe(
            "appointment_cancellation", "Aviso de cancelación", "reservas",
            "appointment.cancelled", "customer", frozenset({"whatsapp"}),
            "Notifica automáticamente al cancelar una visita.",
            "Tu visita en Lumat fue cancelada.",
            cooldown_seconds=0,
            cooldown_scope="source_entity",
            conditions={"origin": "panel"},
            template_event="appointment.cancellation",
            email_backup_allowed=True,
        ),
        _event_recipe(
            "appointment_no_show", "Aviso de no presentación", "reservas",
            "appointment.no_show", "admin", frozenset({"whatsapp", "email"}),
            "Envía un aviso automático al registrar una inasistencia.",
            "Aviso: una visita agendada no se presentó.",
            cooldown_seconds=0,
            cooldown_scope="source_entity",
            template_event="appointment.no_show",
            global_recipient_categories=frozenset({CATEGORY_OPERATIONAL}),
        ),
        RecipeDefinition(
            recipe_id="appointment_reminder",
            name="Recordatorio de visita",
            description="Recuerda al cliente su visita 24 horas antes de la cita.",
            category="reservas",
            trigger_kind="offset",
            event_type="appointment.reminder_due",
            channel_allowed=frozenset({"whatsapp"}),
            parameters=_EVENT_CHANNEL,
            cooldown_seconds=0,
            cooldown_scope="source_entity",
            recipient_target="customer",
            content="Appointment reminder",
            template_event="appointment.reminder.24h",
            email_backup_allowed=True,
        ),
        RecipeDefinition(
            recipe_id="appointment_followup",
            name="Seguimiento de visita",
            description="Pide al equipo el seguimiento de una visita completada, 24 horas después.",
            category="postventa",
            trigger_kind="event",
            event_type="appointment.completed",
            channel_allowed=frozenset({"whatsapp", "email"}),
            parameters=_parameters_for(
                "admin",
                global_recipient_categories=frozenset({CATEGORY_OPERATIONAL}),
            ),
            cooldown_seconds=0,
            cooldown_scope="source_entity",
            recipient_target="admin",
            global_recipient_categories=frozenset({CATEGORY_OPERATIONAL}),
            content="Appointment follow-up: completed visit",
            template_event="appointment.followup.completed",
            delay_seconds=86400,
        ),
        RecipeDefinition(
            recipe_id="appointment_followup_no_show",
            name="Seguimiento de visita no asistida",
            description="Pide al equipo el seguimiento de una visita no asistida, 24 horas después.",
            category="postventa",
            trigger_kind="event",
            event_type="appointment.no_show",
            channel_allowed=frozenset({"whatsapp", "email"}),
            parameters=_parameters_for(
                "admin",
                global_recipient_categories=frozenset({CATEGORY_OPERATIONAL}),
            ),
            cooldown_seconds=0,
            cooldown_scope="source_entity",
            recipient_target="admin",
            global_recipient_categories=frozenset({CATEGORY_OPERATIONAL}),
            content="Appointment follow-up: no-show visit",
            template_event="appointment.followup.no_show",
            delay_seconds=86400,
        ),
        _event_recipe(
            "case_new_request", "Nueva solicitud al equipo", "operacion",
            "case.created", "admin", frozenset({"whatsapp", "email"}),
            "Notifica automáticamente al equipo al recibir una nueva solicitud.",
            "Nueva solicitud de un cliente en Lumat.",
            cooldown_seconds=0,
            cooldown_scope="source_entity",
            template_event="case.new_request",
            global_recipient_categories=frozenset({CATEGORY_OPERATIONAL}),
        ),
        _offset_recipe(
            "appointment_review_request", "Pedir evaluación", "postventa",
            "appointment.review_due", "customer", frozenset({"whatsapp"}),
            "Solicita una evaluación automáticamente después de una visita.",
            "¿Cómo estuvo tu visita? Nos encantaría conocer tu opinión.",
            RecipeParameter("days_after", "Días después de la visita", "number", True, 3),
            cooldown_seconds=7_776_000,
            cooldown_scope="customer",
            template_event="appointment.review_request",
        ),
        _offset_recipe(
            "customer_maintenance", "Mantención periódica", "postventa",
            "customer.maintenance_due", "customer", frozenset({"whatsapp"}),
            "Envía un recordatorio automático según el intervalo configurado.",
            "Ya pasó un tiempo desde tu última mantención. ¿Agendamos una nueva visita?",
            RecipeParameter("months", "Meses desde el último servicio", "number", True, 6),
            cooldown_seconds=0,
            cooldown_scope="source_entity",
            template_event="customer.maintenance",
        ),
        _schedule_recipe(
            "admin_daily_summary", "Resumen diario", "resumenes",
            "admin.daily_summary_due",
            "Envía un resumen diario de la operación al administrador.", "",
            (RecipeParameter("time", "Hora del resumen", "time", True, "07:00"),),
            cooldown_seconds=0,
            cooldown_scope="source_entity",
            global_recipient_categories=frozenset({CATEGORY_OPERATIONAL}),
        ),
        _schedule_recipe(
            "admin_weekly_summary", "Resumen semanal", "resumenes",
            "admin.weekly_summary_due",
            "Envía un resumen semanal de la operación al administrador.", "",
            (RecipeParameter("weekday", "Día de la semana", "weekday", True, 1),
             RecipeParameter("time", "Hora del resumen", "time", True, "07:00")),
            cooldown_seconds=0,
            cooldown_scope="source_entity",
            global_recipient_categories=frozenset({CATEGORY_OPERATIONAL}),
        ),
    )
}

assert all(any(parameter.key == "channel" for parameter in recipe.parameters) for recipe in RECIPES.values())


def get_recipe(recipe_id: str) -> RecipeDefinition | None:
    return RECIPES.get(recipe_id)

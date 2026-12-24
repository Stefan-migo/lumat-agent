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

    def validate_parameters(self, values: dict, *, require_recipients: bool = True) -> dict:
        if not isinstance(values, dict):
            raise ValueError("parameters must be an object")
        specs = {parameter.key: parameter for parameter in self.parameters}
        unknown = values.keys() - specs.keys()
        if unknown:
            raise ValueError(f"unknown parameter: {sorted(unknown)[0]}")
        result = {}
        recipient_keys = {
            parameter.key for parameter in self.parameters
            if parameter.type in RECIPIENT_PARAMETER_TYPES
        }
        global_keys = {
            parameter.key for parameter in self.parameters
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
        return result

    def compile_rule_fields(self, parameters: dict) -> dict:
        if self.trigger_kind not in {"event", "offset", "schedule"} or self.event_type not in ALLOWED_EVENTS:
            raise ValueError("recipe event is not supported")
        values = self.validate_parameters(parameters)
        if self.recipient_target not in {"customer", "admin"}:
            raise ValueError("unsupported recipient target")
        if self.cooldown_scope not in {"source_entity", "customer"}:
            raise ValueError("unsupported cooldown scope")
        if "channel" not in values:
            raise ValueError("recipe has no channel parameter")
        fields = {
            "event_type": self.event_type,
            "conditions": dict(self.conditions),
            "channel": values.get("channel"),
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

"""The MCP authorization endpoint and its consent step (lumat-mcp S9, S10, S13, S18).

`GET /oauth/authorize` is where a remote MCP client sends the user's browser; this module turns
that request into one of three outcomes and nothing else:

* a **consent screen** for a signed-in, eligible user whose request is valid;
* a **local refusal or error page** when the request cannot be trusted (an unvalidated
  `redirect_uri` never becomes a `Location`) or when the user is not eligible (S10: refused
  before any consent exists, and the client learns nothing about flag or role);
* a **redirect back to the client** — the code on approval, the RFC error with `state` and
  `iss` on denial — for everything that survives validation.

What is deliberately *not* hand-written: PKCE method handling, redirect-URI validation, the
error taxonomy, `state`/`iss` on responses and the code value itself all come from Authlib
1.9.11, as S9 requires. `AuthorizationCodeGrant` owns the request validation, `CodeChallenge`
owns the S256 check (narrowed here to S256-only and made mandatory), `IssuerParameter` appends
RFC 9207 `iss`. What the application writes is the integration S8 says it must: the client
record — the pre-registered one from configuration **or** one registered dynamically (S23,
`app/services/mcp_clients.py` resolves, this module adapts) — the consent page, the code store,
and the RFC 8707 `resource` echo — Authlib 1.9.11 has no `resource`/`aud` support at all. A
registered client is not a weaker one: the redirect URI is still compared for exact equality
against what it registered, and PKCE is still mandatory. A request that omits `redirect_uri` is
refused locally as malformed rather than defaulted to the registered URI (see `_authorize`), so
the authorization request and the token exchange always name the same URI.

Authentication is **not** reimplemented. The identity is the panel session (`restore_panel_user`
in `app.panel.deps`), which means the same signed cookie, the same remember-token rotation and
the same reuse detection as the panel. Without a session the browser is sent to the panel login
with the full authorize URL as `next`; there is no second login screen, and there is no way to
authorize with a credential this repo does not already trust.

`/oauth/token` is T4. This module stops at issuing the code; `get_consent_grant`'s sibling for
the token half (`save_token`, `query_authorization_code`, `authenticate_user`) is deliberately
left unimplemented so the endpoint cannot be half-built here.
"""

from __future__ import annotations

from collections import defaultdict
from pathlib import Path
from urllib.parse import quote, urlencode, urlsplit

from authlib.common.urls import add_params_to_uri
from authlib.oauth2 import AuthorizationServer
from authlib.oauth2.rfc6749 import (
    ClientMixin,
    InvalidRequestError,
    OAuth2Error,
    OAuth2Payload,
    OAuth2Request,
)
from authlib.oauth2.rfc6749.grants import AuthorizationCodeGrant
from authlib.oauth2.rfc7636 import CodeChallenge
from authlib.oauth2.rfc9207 import IssuerParameter
from jinja2 import Environment, FileSystemLoader, select_autoescape
from fastapi import APIRouter, Depends, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse, Response
from sqlalchemy.orm import Session

from app.config import Settings, get_settings
from app.mcp.oauth import codes
from app.mcp.oauth.metadata import (
    AUTHORIZATION_ENDPOINT_PATH,
    RESOURCE_SCOPE,
    authorization_endpoint,
    authorization_server_url,
    resource_identifier,
)
from app.mcp.oauth.policy import ResourceMismatch, resolve_requested_resource
from app.models import User
from app.panel.deps import LOGIN_PATH, get_db, restore_panel_user
from app.services import mcp_clients
from app.services.mcp_connections import (
    FLAG_DISABLED,
    NO_USER,
    ROLE_NOT_ELIGIBLE,
    USER_INACTIVE,
    eligibility_denial,
)

router = APIRouter(tags=["mcp-oauth"])

# The authorization request parameters the consent form echoes back. An explicit list, not the
# whole query string: a parameter the client invented must not survive our own form.
FORM_PARAMS = (
    "response_type",
    "client_id",
    "redirect_uri",
    "state",
    "code_challenge",
    "code_challenge_method",
    "resource",
    "scope",
)

# Server-rendered on purpose (S9: "el consentimiento es una pantalla del panel"): no SPA build,
# no JavaScript, nothing a connector flow would have to wait for. The templates are
# self-contained, so no stylesheet request leaves the user's browser during consent.
_TEMPLATES = Environment(
    loader=FileSystemLoader(str(Path(__file__).resolve().parent / "templates")),
    autoescape=select_autoescape(["html"]),
    keep_trailing_newline=True,
)

_HTML_HEADERS = {
    "Cache-Control": "no-store",
    "X-Frame-Options": "DENY",
    "Referrer-Policy": "no-referrer",
    "Content-Security-Policy": "default-src 'none'; style-src 'unsafe-inline'; form-action 'self'",
}


def _consent_headers(redirect_uri: str) -> dict[str, str]:
    """`_HTML_HEADERS` with the client's origin allowed as a form target.

    Chrome applies `form-action` to the *redirects* of a form submission, not only to the URL
    the form posts to. With `form-action 'self'` the approval POST reached this endpoint and the
    browser then refused to follow our `302` to the client's callback — the page stayed, nothing
    loaded, and the client never saw a code. On 2026-12-14 that made the ChatGPT connector hang
    on the consent screen while this server logged a `302` and minted a code per click.
    """
    origin = ""
    try:
        parts = urlsplit(redirect_uri)
        if parts.scheme in {"https", "http"} and parts.netloc:
            origin = f"{parts.scheme}://{parts.netloc}"
    except ValueError:
        origin = ""
    form_action = f"'self' {origin}" if origin else "'self'"
    headers = dict(_HTML_HEADERS)
    headers["Content-Security-Policy"] = (
        f"default-src 'none'; style-src 'unsafe-inline'; form-action {form_action}"
    )
    return headers

# Why the request was refused locally. Keyed by the stable OAuth error code (or our own
# `no_client`), so an operator can match the page against the logs without a stack trace.
_ERROR_MESSAGES = {
    "invalid_request": (
        "La solicitud de autorización no es válida o le falta un parámetro obligatorio. "
        "Este servidor exige PKCE con S256."
    ),
    "invalid_client": "El cliente no está registrado en Lumat.",
    "unauthorized_client": "El cliente no está autorizado para este tipo de solicitud.",
    "invalid_scope": "El alcance solicitado no está disponible para este cliente.",
    "unsupported_response_type": "El tipo de respuesta solicitado no está soportado.",
    "access_denied": "La autorización fue denegada.",
    "invalid_target": "El recurso solicitado no es este servidor MCP.",
    "no_client": (
        "Lumat no tiene un cliente MCP configurado, así que no hay nada que autorizar."
    ),
}

# S10/S13. One message per eligibility reason: the signed-in user is told why, and only the
# signed-in user — this page is ours, never a redirect to the client.
_DENIAL_MESSAGES = {
    FLAG_DISABLED: (
        "El acceso MCP no está habilitado para tu usuario. "
        "Pídele a un administrador que lo habilite en el panel."
    ),
    ROLE_NOT_ELIGIBLE: (
        "Tu rol no puede autorizar el acceso MCP. "
        "Sólo administradores y operadores pueden conectar un cliente."
    ),
    USER_INACTIVE: "Tu usuario está inactivo y no puede autorizar el acceso MCP.",
    NO_USER: "No hay una sesión de panel válida para autorizar esta conexión.",
}

# One method, mandatory (S9). `plain` is not offered even though Authlib knows how to compare
# it: offering it would be a downgrade the discovery document already denies.
SUPPORTED_CODE_CHALLENGE_METHODS = ["S256"]


class InvalidTargetError(InvalidRequestError):
    """RFC 8707 §2: the requested resource is not one this authorization server issues for."""

    error = "invalid_target"


class _OAuth2HTTPResponse(Response):
    """A Starlette response with the mutable `location` Authlib's response hooks expect."""

    @property
    def location(self) -> str | None:
        return self.headers.get("location")

    @location.setter
    def location(self, value: str) -> None:
        self.headers["location"] = value


class _Payload(OAuth2Payload):
    """The request parameters as Authlib wants them: first-value map plus the full list.

    `datalist` matters: RFC 6749 §3.1 forbids repeating a parameter, and Authlib's
    `validate_no_multiple_request_parameter` can only see a repeat if the adapter kept it.
    """

    def __init__(self, items: list[tuple[str, str]]) -> None:
        self._data = dict(items)
        self._datalist: defaultdict[str, list[str]] = defaultdict(list)
        for key, value in items:
            self._datalist[key].append(value)

    @property
    def data(self) -> dict[str, str]:
        return self._data

    @property
    def datalist(self) -> defaultdict[str, list[str]]:
        return self._datalist


class _OAuth2Request(OAuth2Request):
    """Adapter between a Starlette request and Authlib's server-side request object.

    The URI is the *configured* authorization endpoint, not `request.url`: nginx terminates
    TLS in front of the app, so the derived scheme is `http` and Authlib would refuse it as
    insecure (the same reasoning as `metadata.py`). Parameters come from the real request.
    """

    def __init__(self, request: Request, *, uri: str, items: list[tuple[str, str]]) -> None:
        super().__init__(method=request.method, uri=uri, headers=dict(request.headers))
        self.payload = _Payload(items)
        self._items = items

    @property
    def args(self) -> dict[str, str]:
        return dict(self._items)

    @property
    def form(self) -> dict[str, str]:
        return dict(self._items)


class McpOAuthClient(ClientMixin):
    """One OAuth client of this authorization server, as Authlib needs to see it.

    Built from a resolved client (`mcp_clients.resolve`), which is either the pre-registered
    client from configuration (S9) or a row registered through `/oauth/register` (S23). Public
    either way: it has no secret, so identification is the whole story. Every redirect URI is
    compared for exact equality — no normalization, no prefix match, no wildcard — because a
    laxer comparison is how a validated redirect becomes an open one.
    """

    def __init__(
        self, *, client_id: str, redirect_uris: tuple[str, ...], name: str | None
    ) -> None:
        self.client_id = client_id
        self.redirect_uris = redirect_uris
        self.name = name or client_id

    def get_client_id(self) -> str:
        return self.client_id

    def get_default_redirect_uri(self) -> str | None:
        # Only reachable when a request omits `redirect_uri`, which `_authorize` refuses
        # before Authlib sees it. Returning the first registered URI keeps the mixin honest
        # without ever choosing a callback on the client's behalf.
        return self.redirect_uris[0] if self.redirect_uris else None

    def get_allowed_scope(self, scope: str | None) -> str:
        # The single scope of v1. `AuthorizationServer.validate_requested_scope` has already
        # refused anything outside `scopes_supported`, so there is nothing left to narrow.
        return RESOURCE_SCOPE

    def check_redirect_uri(self, redirect_uri: str) -> bool:
        return redirect_uri in self.redirect_uris

    def check_response_type(self, response_type: str | None) -> bool:
        return response_type == "code"

    def check_grant_type(self, grant_type: str | None) -> bool:
        return grant_type in {"authorization_code", "refresh_token"}

    def check_endpoint_auth_method(self, method: str, endpoint: str = "token") -> bool:
        return method == "none"

    def check_client_secret(self, client_secret: str) -> bool:
        return False


class _S256OnlyCodeChallenge(CodeChallenge):
    """PKCE is mandatory, and S256 is the only method accepted (S9).

    Authlib's extension validates a challenge *if one is sent*. v1 requires PKCE on every
    authorization request, so the absent case is refused here — at the authorization endpoint,
    where the user can be told — instead of at the token exchange.
    """

    SUPPORTED_CODE_CHALLENGE_METHOD = SUPPORTED_CODE_CHALLENGE_METHODS

    def validate_code_challenge(self, grant, redirect_uri):
        data = grant.request.payload.data
        if not data.get("code_challenge") or not data.get("code_challenge_method"):
            raise InvalidRequestError(
                "PKCE is required: send 'code_challenge' and 'code_challenge_method=S256'."
            )
        super().validate_code_challenge(grant, redirect_uri)


class _Issuer(IssuerParameter):
    """RFC 9207 `iss`, taken from settings so it matches the metadata document exactly."""

    def __init__(self, settings: Settings) -> None:
        self._settings = settings

    def get_issuer(self) -> str:
        return authorization_server_url(self._settings)


class _AuthorizationCodeGrant(AuthorizationCodeGrant):
    """Saves the code with every binding the token endpoint must verify (T4 reads them).

    Nothing is re-derived at the exchange except the digest: the client, redirect URI, user,
    PKCE challenge and resource all live on the row (see `codes.py`).
    """

    def save_authorization_code(self, code, request) -> None:
        payload = request.payload.data
        resource = resolve_requested_resource(
            payload.get("resource"), resource_identifier(self.server.settings)
        )
        codes.issue(
            self.server.session,
            code=code,
            user_id=request.user.id,
            client_id=request.client.client_id,
            redirect_uri=payload.get("redirect_uri") or self.redirect_uri,
            code_challenge=payload["code_challenge"],
            resource=resource,
            scope=request.scope or RESOURCE_SCOPE,
        )

    def create_authorization_response(self, redirect_uri, grant_user):
        status, body, headers = super().create_authorization_response(redirect_uri, grant_user)
        # RFC 8707 echo: a client that asked for a resource gets it back, bound. Errors (the
        # denial path) never reach here — Authlib turns them into an error redirect.
        requested = self.request.payload.data.get("resource")
        if requested:
            headers = [
                (key, add_params_to_uri(value, {"resource": requested}))
                if key.lower() == "location"
                else (key, value)
                for key, value in headers
            ]
        return status, body, headers


class _AuthorizationServer(AuthorizationServer):
    """Lumat as authorization server (S7), configured per request from settings.

    A fresh instance per request on purpose: settings are configuration, and a value that only
    applies after a restart is a value an operator will get wrong once. The session is the
    request's, so the caller (`get_db`) owns the commit.
    """

    def __init__(
        self,
        *,
        settings: Settings,
        session: Session,
        client: McpOAuthClient | None,
    ) -> None:
        super().__init__(scopes_supported=[RESOURCE_SCOPE])
        self.settings = settings
        self.session = session
        self._client = client
        self.register_grant(_AuthorizationCodeGrant, [_S256OnlyCodeChallenge(required=True)])
        self.register_extension(_Issuer(settings))

    def query_client(self, client_id: str) -> McpOAuthClient | None:
        if self._client is None or client_id != self._client.client_id:
            return None
        return self._client

    def save_token(self, token, request):  # pragma: no cover - T4 owns the token endpoint
        raise NotImplementedError("the token endpoint is T4")

    def send_signal(self, name, *args, **kwargs) -> None:
        return None

    def get_error_uri(self, request, error) -> None:
        return None

    def create_oauth2_request(self, request):
        # The route always builds the adapter; accepting a raw Starlette request here would
        # mean a second, divergent way to read the parameters.
        if not isinstance(request, OAuth2Request):
            raise TypeError("build an _OAuth2Request before calling the server")
        return request

    def handle_response(self, status_code, payload, headers):
        if status_code in {301, 302, 303, 307, 308}:
            return _OAuth2HTTPResponse(status_code=status_code, headers=dict(headers))
        return JSONResponse(content=payload, status_code=status_code, headers=dict(headers))


@router.get(AUTHORIZATION_ENDPOINT_PATH, include_in_schema=False)
async def authorize(request: Request, session: Session = Depends(get_db)) -> Response:
    """Render the consent screen for a valid request, or refuse it."""
    return _authorize(
        request,
        session=session,
        items=list(request.query_params.multi_items()),
        decision="render",
    )


@router.post(AUTHORIZATION_ENDPOINT_PATH, include_in_schema=False)
async def authorize_decision(request: Request, session: Session = Depends(get_db)) -> Response:
    """Apply the user's decision from the consent form.

    The form carries the OAuth parameters again and they are re-validated here — including
    eligibility, so an admin turning the flag off between the screen and the click wins. A
    denial stores no code: it returns the RFC error to the client with `state` echoed.

    No separate CSRF token: the panel session cookie is `SameSite=Lax` (see `app/main.py`),
    so a cross-site POST arrives without a session and lands on the login redirect, which is
    the panel's own posture for every state-changing POST it has.
    """
    form = await request.form()
    items = [(key, str(value)) for key, value in form.multi_items() if key != "decision"]
    return _authorize(
        request,
        session=session,
        items=items,
        decision=str(form.get("decision") or ""),
    )


def _authorize(
    request: Request,
    *,
    session: Session,
    items: list[tuple[str, str]],
    decision: str,
) -> Response:
    """One path for both verbs, so GET and POST cannot disagree about validation."""
    settings = get_settings()

    # Carries only the rotated remember cookie, if the panel session had to be refreshed.
    cookie_carrier = Response()
    user = restore_panel_user(request, session, cookie_carrier)
    if user is None:
        return _carry(cookie_carrier, _login_redirect(request, items))

    client = _resolve_client(settings, session, dict(items).get("client_id"))
    if client is None:
        # Two different absences, two different answers, neither of them a redirect:
        #
        # * no client is configured *and* registration is off — nothing could ever authorize
        #   here, so the answer is the local `no_client` page (S9's fail-closed shape);
        # * otherwise the request named a client that does not exist or was revoked (S23).
        #   `invalid_client` says only that, which is all an unauthenticated caller may learn.
        if mcp_clients.configured_client(settings) is None and not settings.mcp_dcr_enabled:
            return _carry(cookie_carrier, _render_html(503, "no_client"))
        return _carry(cookie_carrier, _render_html(400, "invalid_client"))

    # Presence, not validation: Authlib owns the exact-match check, and it only allows an error
    # to be redirected *after* that check passes. Requiring the parameter removes the
    # registered-default branch (RFC 6749 §3.1.2 makes it optional when one URI is registered;
    # RFC 9700 §2.1 recommends requiring it), so the authorization request and the token
    # exchange can never disagree about which redirect URI the code is bound to.
    if not dict(items).get("redirect_uri"):
        return _carry(cookie_carrier, _render_html(400, "invalid_request"))

    server = _AuthorizationServer(settings=settings, session=session, client=client)
    oauth_request = _OAuth2Request(
        request, uri=authorization_endpoint(settings), items=items
    )

    try:
        grant = server.get_consent_grant(oauth_request, end_user=user)
        resource = _resolved_resource(settings, oauth_request, grant.redirect_uri)
    except OAuth2Error as error:
        return _carry(cookie_carrier, _error_response(server, error))
    except ValueError:
        # Authlib refuses a description with characters RFC 6749 forbids, and a client can put
        # anything in `response_type`. That is a malformed request, not a server fault.
        return _carry(cookie_carrier, _render_html(400, "invalid_request"))

    # S10/S13: eligibility is decided here, before any consent screen exists.
    denial = eligibility_denial(user)
    if denial is not None:
        return _carry(
            cookie_carrier,
            _render_html(403, denial, message=_DENIAL_MESSAGES[denial], user=user),
        )

    if decision == "render":
        return _carry(
            cookie_carrier,
            _render_consent(client, user, items, resource),
        )
    if decision == "approve":
        response = server.create_authorization_response(
            oauth_request, grant_user=user, grant=grant
        )
        return _carry(cookie_carrier, response)
    if decision == "deny":
        response = server.create_authorization_response(
            oauth_request, grant_user=None, grant=grant
        )
        return _carry(cookie_carrier, response)
    return _carry(cookie_carrier, _render_html(400, "invalid_request"))


def _resolve_client(
    settings: Settings, session: Session, client_id: object
) -> McpOAuthClient | None:
    """The client this request names, or `None` when it resolves to nothing.

    `mcp_clients.resolve` owns the rule — configuration first, then a non-revoked registered
    row, and registration only while `MCP_DCR_ENABLED` is on (S23) — so `authorize` and
    `token` cannot disagree about which clients exist. This function only adapts the resolved
    record to the Authlib `ClientMixin` the grant needs.
    """
    resolved = mcp_clients.resolve(session, settings, client_id)
    if resolved is None:
        return None
    return McpOAuthClient(
        client_id=resolved.client_id,
        redirect_uris=resolved.redirect_uris,
        name=resolved.client_name,
    )


def _resolved_resource(
    settings: Settings, oauth_request: _OAuth2Request, redirect_uri: str | None
) -> str:
    """The RFC 8707 resource this code will be bound to — validated, never re-derived."""
    try:
        return resolve_requested_resource(
            oauth_request.payload.data.get("resource"), resource_identifier(settings)
        )
    except ResourceMismatch as mismatch:
        raise InvalidTargetError(
            description="The requested resource is not this MCP server.",
            redirect_uri=redirect_uri,
            state=oauth_request.payload.state,
        ) from mismatch


def _error_response(server: _AuthorizationServer, error: OAuth2Error) -> Response:
    """Send the RFC error to the client, or show it locally when no URI is trusted yet."""
    if not error.redirect_uri:
        # RFC 6749 §4.1.2.1: without a validated redirect URI the error is not redirected.
        return _render_html(400, error.error or "invalid_request")
    status, _body, headers = error(error.redirect_uri)
    response = _OAuth2HTTPResponse(status_code=status, headers=dict(headers))
    # Same RFC 9207 hook the successful path uses: `iss` belongs on error responses too.
    server.execute_hook("after_create_authorization_response", response)
    return response


def _render_html(
    status: int,
    code: str,
    *,
    message: str | None = None,
    user: User | None = None,
) -> HTMLResponse:
    body = _TEMPLATES.get_template("error.html").render(
        code=code,
        message=message or _ERROR_MESSAGES.get(code, _ERROR_MESSAGES["invalid_request"]),
        username=user.username if user is not None else None,
    )
    return HTMLResponse(body, status_code=status, headers=_HTML_HEADERS)


def _render_consent(
    client: McpOAuthClient,
    user: User,
    items: list[tuple[str, str]],
    resource: str,
) -> HTMLResponse:
    """The consent screen: what is granted (S18), for whom, and the request echoed back."""
    received = dict(items)
    params = [
        (name, received[name]) for name in FORM_PARAMS if name in received
    ]
    # The validated resource, not whatever the client typed: the screen and the code agree.
    if "resource" in received:
        params = [
            (name, value if name != "resource" else resource) for name, value in params
        ]
    body = _TEMPLATES.get_template("consent.html").render(
        client_name=client.name,
        username=user.username,
        role=user.role.value,
        action=AUTHORIZATION_ENDPOINT_PATH,
        params=params,
    )
    return HTMLResponse(
        body, status_code=200, headers=_consent_headers(received.get("redirect_uri", ""))
    )


def _login_redirect(
    request: Request, items: list[tuple[str, str]]
) -> RedirectResponse:
    """Send the browser to the panel's own login, carrying the whole authorize request.

    There is no second login (S9): the panel session is the identity. `next` is the exact
    request — path and parameters — so the panel login receives the authorize URL and resumes it
    after a successful sign-in (the panel gate honours only a same-origin absolute path, which
    is exactly what this value is).

    The parameters come from the caller's `items`, not from `request.url.query`, because the
    consent step is a POST and carries them in its body: reading the query built a bare
    `/oauth/authorize`, so a user who signed in and approved in one go came back to a request
    with no parameters at all. The `decision` field never travels back — after signing in the
    screen is rendered again and the user decides then.
    """
    query = urlencode(items)
    next_path = f"{request.url.path}?{query}" if query else request.url.path
    return RedirectResponse(
        f"{LOGIN_PATH}?next={quote(next_path, safe='')}", status_code=303
    )


def _carry(cookie_carrier: Response, response: Response) -> Response:
    """Copy the cookies the panel session rotated onto the response we actually return.

    `restore_panel_user` rotates the remember token on every authenticated request; dropping
    that `Set-Cookie` would leave the browser holding a revoked token and the next visit would
    look like reuse. Only `Set-Cookie` is copied — the carrier exists for nothing else.
    """
    for key, value in cookie_carrier.raw_headers:
        if key.lower() == b"set-cookie":
            response.raw_headers.append((key, value))
    return response

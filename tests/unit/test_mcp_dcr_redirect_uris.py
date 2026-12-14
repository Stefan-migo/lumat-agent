"""T17/T18 — the DCR redirect-URI policy (lumat-mcp S23), pure and database-free.

S23 opens client registration only as far as a **host allowlist** allows: a `redirect_uri` is
accepted when it is `https://`, has no fragment, no wildcard host, and its host appears in
`MCP_DCR_REDIRECT_HOSTS`. That policy is one function with no I/O, so it is pinned here instead
of through the endpoint: every branch of it has to be visible on its own, because the endpoint
test can only show the handful of shapes it happens to send.

The refusals carry the offending host in their own message. That is deliberate — S23 makes the
refusal the mechanism by which an operator discovers the real ChatGPT callback host — and it is
also the reason no test here accepts a refusal that only says "invalid".
"""

from __future__ import annotations

import pytest


def _service():
    """The service module, imported inside the helper (L16: per-test failure, not collection)."""
    from app.services import mcp_clients

    return mcp_clients


HOSTS = ("chatgpt.test", "lumat.test")


def _refusal(uris, *, hosts=HOSTS) -> object:
    """Run the policy and return the refusal it raises; a pass is a failed assertion."""
    service = _service()
    with pytest.raises(service.RegistrationRefused) as caught:
        service.validate_redirect_uris(uris, hosts=hosts)
    return caught.value


def test_an_allowed_https_uri_is_accepted_as_given():
    """The registered value is the exact string later compared, never a normalized copy."""
    service = _service()

    result = service.validate_redirect_uris(
        ["https://chatgpt.test/connector/oauth/callback"], hosts=HOSTS
    )

    assert result == ("https://chatgpt.test/connector/oauth/callback",)


def test_the_allowlist_matches_the_host_case_insensitively():
    """A host is a host: `ChatGPT.test` in configuration must not reject `chatgpt.test`."""
    service = _service()

    result = service.validate_redirect_uris(
        ["https://ChatGPT.test/cb", "https://lumat.test/cb"], hosts=("CHATGPT.TEST", "Lumat.Test")
    )

    # Returned as sent: the comparison is case-insensitive, the stored string is the client's.
    assert result == ("https://ChatGPT.test/cb", "https://lumat.test/cb")


def test_a_port_does_not_change_the_allowlisted_host():
    service = _service()

    assert service.validate_redirect_uris(["https://chatgpt.test:443/cb"], hosts=HOSTS) == (
        "https://chatgpt.test:443/cb",
    )


def test_a_host_outside_the_allowlist_is_refused_and_named():
    """S23: the refusal names the host — that is how the real callback host is discovered."""
    refusal = _refusal(["https://evil.test/collect"])

    assert refusal.reason == _service().HOST_NOT_ALLOWED
    assert refusal.host == "evil.test"
    assert "evil.test" in str(refusal)


@pytest.mark.parametrize(
    ("uri", "reason_name"),
    [
        # S23: `https://` only — a plaintext callback would carry the code in the clear.
        ("http://chatgpt.test/cb", "INSECURE_REDIRECT_URI"),
        # S23: no wildcard host. `*.chatgpt.test` is not a host, it is a promise to match one.
        ("https://*.chatgpt.test/cb", "WILDCARD_HOST"),
        ("https://chat*.test/cb", "WILDCARD_HOST"),
        # S23: no fragment.
        ("https://chatgpt.test/cb#fragment", "MALFORMED_REDIRECT_URI"),
        # A URI with no host cannot be allowlisted, so it cannot be trusted.
        ("https:///cb", "MALFORMED_REDIRECT_URI"),
        ("chatgpt.test/cb", "MALFORMED_REDIRECT_URI"),
        # A credential in the URI would be a secret of a public client we do not have.
        ("https://user:pass@chatgpt.test/cb", "MALFORMED_REDIRECT_URI"),
    ],
)
def test_an_unsafe_redirect_uri_shape_is_refused(uri: str, reason_name: str):
    refusal = _refusal([uri])

    assert refusal.reason == getattr(_service(), reason_name)
    assert uri not in {None, ""}
    # Whatever the shape, the answer never claims the host was fine.
    assert refusal.reason != _service().HOST_NOT_ALLOWED or "*" in uri


def test_between_one_and_five_redirect_uris_are_accepted():
    service = _service()

    five = [f"https://chatgpt.test/cb{i}" for i in range(5)]
    assert service.validate_redirect_uris(five, hosts=HOSTS) == tuple(five)


def test_an_empty_redirect_uri_list_is_refused():
    refusal = _refusal([])

    assert refusal.reason == _service().REDIRECT_URI_COUNT
    assert "1" in str(refusal) and "5" in str(refusal)


def test_more_than_five_redirect_uris_are_refused():
    """S23 accepts at most five; the sixth is refused rather than truncated."""
    six = [f"https://chatgpt.test/cb{i}" for i in range(6)]

    refusal = _refusal(six)

    assert refusal.reason == _service().REDIRECT_URI_COUNT
    assert "6" in str(refusal)


def test_only_the_public_client_auth_method_is_accepted():
    """S23: a public client is the only kind this server registers; a secret is refused."""
    service = _service()

    assert service.require_public_client("none") is None
    for method in ("client_secret_basic", "client_secret_post", "", None):
        with pytest.raises(service.RegistrationRefused) as caught:
            service.require_public_client(method)
        assert caught.value.reason == service.SECRET_AUTH_METHOD


def test_the_allowlist_is_read_from_a_comma_separated_setting():
    """`MCP_DCR_REDIRECT_HOSTS` is a plain comma-separated list, empty by default."""
    service = _service()

    class _Settings:
        mcp_dcr_redirect_hosts = " chatgpt.test , ,Lumat.Test "

    assert service.allowed_hosts(_Settings()) == ("chatgpt.test", "lumat.test")

    class _Empty:
        mcp_dcr_redirect_hosts = ""

    assert service.allowed_hosts(_Empty()) == ()

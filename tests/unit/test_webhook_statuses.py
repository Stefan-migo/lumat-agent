"""Unit tests for Meta delivery callback handling (statuses)."""

from app.webhook.ingest import _delivery_error, _error_code_from_message


def test_delivery_error_formats_meta_nested_error_details():
    error, code = _delivery_error({
        "errors": [{
            "code": 131053,
            "title": "Media upload error",
            "error_data": {"details": "Audio could not be processed"},
        }]
    })

    assert error == "131053: Media upload error — Audio could not be processed"
    assert code == "131053"


def test_delivery_error_uses_fallback_without_errors():
    error, code = _delivery_error({})

    assert error == "Meta no informó el motivo"
    assert code is None


def test_delivery_error_caps_reason_at_2000_characters():
    error, _ = _delivery_error({
        "errors": [{"code": 1, "message": "x" * 3000}]
    })

    assert len(error) == 2000


def test_delivery_error_prefers_error_data_details_over_the_repeated_message():
    """Measured on 131053: title and message both read "Media upload error".

    The detail is the only field that names the cause, so preferring `message`
    left every audio failure with a code and no reason.
    """
    error, code = _delivery_error({
        "errors": [{
            "code": 131053,
            "title": "Media upload error",
            "message": "Media upload error",
            "error_data": {
                "details": (
                    "Audio file uploaded with mimetype as audio/ogg, however on "
                    "processing it is of type application/octet-stream."
                )
            },
        }]
    })

    assert error == (
        "131053: Media upload error — Audio file uploaded with mimetype as "
        "audio/ogg, however on processing it is of type application/octet-stream."
    )
    assert code == "131053"


def test_error_code_from_message_recovers_all_stored_codes():
    assert _error_code_from_message("131053: A — x; 132000: B — y") == "131053,132000"
    assert _error_code_from_message("131053 — Audio rejected") == "131053"
    assert _error_code_from_message("500") == "500"
    assert _error_code_from_message("Meta no informó el motivo") is None
    assert _error_code_from_message(None) is None


def test_error_code_round_trips_delivery_error_with_separator_text():
    error, code = _delivery_error({
        "errors": [
            {
                "code": 131053,
                "title": "Media: upload — error",
                "error_data": {"details": "bad; 132000: not a code — literal"},
            },
            {
                "code": 132000,
                "title": "Second",
                "message": "reason; with — separators: and colon",
            },
        ]
    })

    assert code == "131053,132000"
    assert _error_code_from_message(error) == "131053,132000"


def test_error_code_ignores_missing_codes_and_separator_text():
    error, code = _delivery_error({
        "errors": [
            {"title": "404: not a code", "message": "reason; 999: still text"},
            {"code": 131047, "title": "Re-engagement", "message": "window — closed"},
        ]
    })

    assert code == "131047"
    assert _error_code_from_message(error) == "131047"


def test_error_code_is_none_when_entries_have_no_code():
    error, code = _delivery_error({
        "errors": [
            {"title": "131047: text-only title", "message": "no code; 999: here"}
        ]
    })

    assert code is None
    assert _error_code_from_message(error) is None


def test_error_code_never_invents_codes_from_numeric_missing_code_text():
    for errors in (
        [{"title": "404"}],
        [{"message": "500"}],
        [{"title": "404", "message": "500"}],
    ):
        error, code = _delivery_error({"errors": errors})
        assert code is None, errors
        assert _error_code_from_message(error) is None, (errors, error)


def test_error_code_keeps_real_codes_next_to_numeric_missing_code_entries():
    error, code = _delivery_error({
        "errors": [
            {"title": "404", "message": "500"},
            {"code": 131047, "title": "Re-engagement", "message": "window closed"},
        ]
    })
    assert code == "131047"
    assert _error_code_from_message(error) == "131047"

from app.services.captured_fields import normalize_captured


def test_captured_fields_allowlist_aliases_and_order():
    assert normalize_captured({
        "urgencia": "alta", "_pending": "x", "_asked": "x", "consent": True,
        "direccion_calle": "x", "equipment_type": "x",
        "nombre": " Ana ", "correo": " ana@example.test ", "telefono": " 123 ",
        "comuna": " Ñuñoa ", "direccion": " Calle Uno ",
        "tipo_equipo": " Calefont ", "failure": " No enciende ",
    }) == {
        "name": "Ana", "email": "ana@example.test", "phone": "123",
        "comuna": "Ñuñoa", "address": "Calle Uno", "equipment": "Calefont",
        "failure": "No enciende",
    }


def test_canonical_key_precedes_alias_and_rows_are_emitted_once():
    assert normalize_captured({
        "address": "  canonical ", "direccion": "alias", "name": "canonical name",
        "nombre": "alias name",
    }) == {"name": "canonical name", "address": "canonical"}


def test_empty_canonical_falls_back_to_alias():
    assert normalize_captured({"address": "  ", "direccion": " Calle "}) == {
        "address": "Calle",
    }


def test_non_scalar_empty_and_null_values_are_absent():
    assert normalize_captured({
        "name": "", "email": None, "phone": {}, "comuna": [], "address": 0,
        "equipment": False, "failure": {"text": "bad"},
    }) == {"address": "0", "equipment": "False"}


def test_all_unusable_values_return_none():
    assert normalize_captured({"name": "", "nombre": None, "urgencia": "alta"}) is None
    assert normalize_captured(None) is None

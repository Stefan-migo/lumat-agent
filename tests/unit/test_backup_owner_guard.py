from types import SimpleNamespace

import pytest
from fastapi import HTTPException

from app.panel.api.deps import require_backup_owner_json


def test_backup_owner_guard_allows_explicit_owner_capability():
    user = SimpleNamespace(backup_owner=True)

    assert require_backup_owner_json(user) is user


@pytest.mark.parametrize(
    "user",
    [
        SimpleNamespace(backup_owner=False),
        SimpleNamespace(backup_owner=None),
        SimpleNamespace(),
    ],
)
def test_backup_owner_guard_denies_by_default(user):
    with pytest.raises(HTTPException) as error:
        require_backup_owner_json(user)

    assert error.value.status_code == 403
    assert error.value.detail == "backup owner required"

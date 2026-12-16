"""Without the Microsoft app registration and a client credential, sync work is skipped instead of
failing and retrying for hours."""

import pytest

from app.core.config import get_settings
from app.workers import tasks

PRINCIPAL = "11111111-1111-1111-1111-111111111111"


@pytest.fixture
def unconfigured(monkeypatch):
    def use(**update):
        settings = get_settings().model_copy(update=update)
        monkeypatch.setattr(tasks, "get_settings", lambda: settings)

    return use


def _no_backend(*_a, **_kw):
    raise AssertionError("must not open Redis, the database or Graph")


@pytest.mark.parametrize(
    "update",
    [
        {"entra_client_secret": "", "entra_client_cert_path": ""},
        {"entra_client_id": ""},
        {"entra_tenant_id": ""},
    ],
)
async def test_sync_work_is_skipped_until_microsoft_is_configured(
    unconfigured, monkeypatch, update
):
    unconfigured(**update)
    monkeypatch.setattr(tasks, "worker_redis", _no_backend)
    monkeypatch.setattr(tasks, "worker_session", _no_backend)
    monkeypatch.setattr(tasks.celery_app, "send_task", _no_backend)

    assert not tasks.microsoft_ready()
    assert await tasks._sync(PRINCIPAL, "calendar") == {"skipped": "microsoft 365 not configured"}
    assert await tasks._delta_all() == 0
    assert await tasks._connect(PRINCIPAL) == {"skipped": "microsoft 365 not configured"}


def test_secret_or_certificate_counts_as_configured(unconfigured):
    assert tasks.microsoft_ready()  # the test settings carry a client secret
    unconfigured(entra_client_secret="", entra_client_cert_path="/run/secrets/entra.pem")
    assert tasks.microsoft_ready()

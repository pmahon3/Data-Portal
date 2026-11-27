"""
Creating a storage instance when PostgreSQL can't be reached, or fails

Calls the create-instance endpoint with a real database session pointed at a PostgreSQL that isn't
there, or with the database query replaced by one that raises: no database, Keycloak or storage
needed. Requests succeed again once the database is back
through the connection pool's pre-ping, which isn't tested here.
"""

import asyncio
import os

import pytest
from asyncpg.exceptions import InvalidPasswordError
from fastapi import HTTPException

# Read when the endpoints are imported; nothing listens there
os.environ.setdefault("DATABASE_URL", "postgresql+asyncpg://unused:unused@127.0.0.1:1/unused")

# Imported before the endpoints, as the app does, to avoid an import cycle
import core.services.filetree  # noqa: E402,F401
from sqlalchemy.exc import ProgrammingError  # noqa: E402
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine  # noqa: E402

from api.v0_1.common.models import S3InstanceCreate  # noqa: E402
from api.v0_1.endpoints import instances as endpoint  # noqa: E402
from core.services.instances.InstanceManager import InstanceManager  # noqa: E402

UNREACHABLE = {
    "nothing listening": "postgresql+asyncpg://user:pass@127.0.0.1:1/inn_db",
    # What the deployment rendered when service discovery found no database
    "no host in the address": "postgresql+asyncpg://user:pass@/inn_db",
}

# A database error other than an unreachable database, and the driver's message in it
DRIVER_ERRORS = {
    "a missing table": (
        ProgrammingError("SELECT ...", {}, Exception('relation "folders" does not exist')),
        'relation "folders" does not exist',
    ),
    # asyncpg raises this itself, not as a SQLAlchemy error
    "wrong credentials": (
        InvalidPasswordError('password authentication failed for user "inn"'),
        'password authentication failed for user "inn"',
    ),
}


def create_instance(database_url: str) -> tuple[int, str]:
    """Create an S3 storage instance with the database at ``database_url``; return the HTTP status
    and the response's detail."""
    config = S3InstanceCreate(
        flavour="s3", instance_name="new-instance", instance_url="http://storage.invalid",
        aws_access_key_id="key", aws_secret_access_key="secret",
    )

    async def run():
        engine = create_async_engine(database_url)
        try:
            async with AsyncSession(engine) as session:
                await endpoint.create_instance(config, {}, InstanceManager(), None, None, session)
            return 201, ""
        except HTTPException as refused:
            return refused.status_code, refused.detail
        finally:
            await engine.dispose()

    return asyncio.run(run())


@pytest.mark.parametrize("database_url", UNREACHABLE.values(), ids=UNREACHABLE.keys())
def test_an_unreachable_database_is_reported_as_unavailable(database_url):
    status, _ = create_instance(database_url)
    assert status == 503


def fail_the_query(monkeypatch, error):
    async def fails(session):
        raise error

    monkeypatch.setattr(InstanceManager, "get_existing_bucket_names", staticmethod(fails))


@pytest.mark.parametrize("error, _", DRIVER_ERRORS.values(), ids=DRIVER_ERRORS.keys())
def test_another_database_error_is_still_an_internal_error(monkeypatch, error, _):
    fail_the_query(monkeypatch, error)
    status, _ = create_instance(UNREACHABLE["nothing listening"])
    assert status == 500


@pytest.mark.xfail(strict=True, reason="the driver's message is sent to the client in the error's detail")
@pytest.mark.parametrize("error, driver_message", DRIVER_ERRORS.values(), ids=DRIVER_ERRORS.keys())
def test_the_drivers_message_is_not_sent_to_the_client(monkeypatch, error, driver_message):
    fail_the_query(monkeypatch, error)
    _, detail = create_instance(UNREACHABLE["nothing listening"])
    assert driver_message not in detail

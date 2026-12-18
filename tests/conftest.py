"""Every test gets its own schema in the one test database, migrated and dropped again afterwards."""
import os
import threading
import uuid
from contextlib import ExitStack

import psycopg
import pytest
from psycopg import sql
from psycopg.conninfo import make_conninfo

from odcl import migrate
from odcl.server import make_server


@pytest.fixture
def empty_database():
    """A database URL whose search path is a fresh schema with no catalog tables in it yet."""
    base = os.environ.get("ODCL_TEST_DATABASE_URL")
    if not base:
        if os.environ.get("CI"):
            pytest.fail("ODCL_TEST_DATABASE_URL is not set")
        pytest.skip("set ODCL_TEST_DATABASE_URL to a PostgreSQL database the tests may create schemas in")
    schema = "test_" + uuid.uuid4().hex[:12]
    with psycopg.connect(base, autocommit=True) as db:
        db.execute(sql.SQL("CREATE SCHEMA {}").format(sql.Identifier(schema)))
    try:
        yield make_conninfo(base, options=f"-c search_path={schema}")
    finally:
        with psycopg.connect(base, autocommit=True) as db:
            db.execute(sql.SQL("DROP SCHEMA {} CASCADE").format(sql.Identifier(schema)))


@pytest.fixture
def database(empty_database):
    migrate(empty_database)
    return empty_database


@pytest.fixture
def start_http():
    """Run local HTTP servers until teardown, including when a test fails."""
    with ExitStack() as servers:
        def start(server):
            servers.enter_context(server)
            # shutdown() waits for the next poll. The default adds 500 ms per idle server.
            thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True)
            thread.start()
            servers.callback(thread.join)
            servers.callback(server.shutdown)
            return f"http://127.0.0.1:{server.server_port}"
        yield start


@pytest.fixture
def serve(database, start_http):
    """Start an odcl server on this test's schema."""
    def start(**options):
        return start_http(make_server(database, host="127.0.0.1", port=0, **options))
    return start

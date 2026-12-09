import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent))

from harness import ServerProc  # noqa: E402


@pytest.fixture
def server(tmp_path):
    srv = ServerProc(tmp_path / "srv").start()
    yield srv
    srv.stop()


@pytest.fixture
def client(server):
    c = server.paired_client()
    yield c
    c.close()


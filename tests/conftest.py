"""ropeyard-08 红测共享夹具：隔离库 + 换接 app 全局连接的 TestClient。"""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

TESTS_DIR = Path(__file__).resolve().parent
if str(TESTS_DIR) not in sys.path:
    sys.path.insert(0, str(TESTS_DIR))

from ry_f08_common import make_isolated_db  # noqa: E402


@pytest.fixture
def f08_conn(tmp_path):
    """植入「等外检却正式发运」夹具的隔离连接（每测试独立库）。"""
    import os

    old_env = os.environ.get("ROPEYARD_DB")
    conn = make_isolated_db(tmp_path / "ropeyard_f08.db")
    try:
        yield conn
    finally:
        conn.close()
        if old_env is None:
            os.environ.pop("ROPEYARD_DB", None)
        else:
            os.environ["ROPEYARD_DB"] = old_env


@pytest.fixture
def f08_client(f08_conn):
    """把 app 的全局单连接换成本测试隔离库，登录 foreman 后返回带 X-Token 的客户端。"""
    import app as app_module
    from fastapi.testclient import TestClient

    old_conn = app_module._conn
    app_module._conn = f08_conn
    try:
        with TestClient(app_module.app) as client:
            r = client.post(
                "/api/login", json={"username": "foreman", "password": "rope-demo"}
            )
            assert r.status_code == 200, r.text
            client.headers.update({"X-Token": r.json()["token"]})
            yield client
    finally:
        app_module._conn = old_conn

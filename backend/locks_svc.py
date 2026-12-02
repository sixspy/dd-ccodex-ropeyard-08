"""争用锁：机次结批、卷盘裁切、配组锁定互斥。"""
from __future__ import annotations

import sqlite3
from datetime import datetime, timezone

from backend.db import row_dict, rows_dict
from backend.rules import RuleError


def _now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


# ropeyard-08 并发段占位键（逐字钉死，禁止改名/分片）：
# 等级发运互斥——同一时刻只允许一个「等级判定 + 正式发运落库」临界区。
GRADE_SHIP_MUTEX_KEY = "等级发运互斥"


class GradeShipContention(RuleError):
    """等级发运互斥令牌已被在途请求持有；落败方只记争用痕，不写业务。"""

    def __init__(self, key: str, holder: str, existing_holder: str | None = None):
        super().__init__(f"等级发运互斥令牌被占用: {key} holder={holder}")
        self.key = key
        self.holder = holder
        self.existing_holder = existing_holder


def grade_ship_mutex_key() -> str:
    return GRADE_SHIP_MUTEX_KEY


def acquire_grade_ship_token(
    conn: sqlite3.Connection, holder: str, reason: str = "等级发运互斥·等外拒发", actor: str = ""
) -> dict:
    """原子抢占「等级发运互斥」令牌。

    以 yard_locks.lock_key UNIQUE 为原子仲裁：INSERT 成功即持牌并立即提交，
    跨连接/跨请求可见；键已被他人持有则回滚失败语句并抛 GradeShipContention。
    """
    key = GRADE_SHIP_MUTEX_KEY
    try:
        conn.execute(
            "INSERT INTO yard_locks(lock_key,holder,reason,created_at) VALUES(?,?,?,?)",
            (key, str(holder), reason, _now()),
        )
        conn.commit()
    except sqlite3.IntegrityError as e:
        conn.rollback()
        row = conn.execute(
            "SELECT holder FROM yard_locks WHERE lock_key=?", (key,)
        ).fetchone()
        existing = row["holder"] if row is not None else None
        raise GradeShipContention(key, str(holder), existing) from e
    return row_dict(
        conn.execute("SELECT * FROM yard_locks WHERE lock_key=?", (key,)).fetchone()
    )  # type: ignore[return-value]


def release_grade_ship_token(conn: sqlite3.Connection, holder: str) -> None:
    """只释放自己持有的令牌；他人令牌不得误删。"""
    conn.execute(
        "DELETE FROM yard_locks WHERE lock_key=? AND holder=?",
        (GRADE_SHIP_MUTEX_KEY, str(holder)),
    )
    conn.commit()


def acquire(conn: sqlite3.Connection, lock_key: str, holder: str, reason: str) -> dict:
    existing = conn.execute("SELECT * FROM yard_locks WHERE lock_key=?", (lock_key,)).fetchone()
    if existing:
        row = row_dict(existing)
        if row and row["holder"] != holder:
            raise RuleError(f"锁被占用: {lock_key} / {row['holder']}")
        return row  # type: ignore[return-value]
    conn.execute(
        "INSERT INTO yard_locks(lock_key,holder,reason,created_at) VALUES(?,?,?,?)",
        (lock_key, holder, reason, _now()),
    )
    return row_dict(conn.execute("SELECT * FROM yard_locks WHERE lock_key=?", (lock_key,)).fetchone())  # type: ignore[return-value]


def release(conn: sqlite3.Connection, lock_key: str, holder: str) -> None:
    row = conn.execute("SELECT * FROM yard_locks WHERE lock_key=?", (lock_key,)).fetchone()
    if not row:
        return
    if row["holder"] != holder:
        raise RuleError("无权释放他人锁")
    conn.execute("DELETE FROM yard_locks WHERE lock_key=?", (lock_key,))


def list_locks(conn: sqlite3.Connection) -> list[dict]:
    return rows_dict(conn.execute("SELECT * FROM yard_locks ORDER BY id").fetchall())


def run_lock_key(run_id: int) -> str:
    return f"twist-run:{run_id}"


def reel_lock_key(reel_id: int) -> str:
    return f"reel-cut:{reel_id}"


def lot_lock_key(lot_id: int) -> str:
    return f"yarn-lot:{lot_id}"

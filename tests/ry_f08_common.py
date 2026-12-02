"""ropeyard-08 共用夹具：「等外检却正式发运」事故场景。

三个红测（ry_f08_reject_grade / ry_f08_mirage_reject / ry_f08_race_reject）
与 scripts/race_ry_f08_reject.py 共用同一份 fixtures/ry_f08_reject_grade.json，
保证「先用夹具复现事故」只有一个事实来源。

本模块不依赖 pytest，可被脚本直接 sys.path 导入。
"""
from __future__ import annotations

import json
import os
import sqlite3
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
FIXTURE_PATH = ROOT / "fixtures" / "ry_f08_reject_grade.json"

MUTEX_KEY = "等级发运互斥"
CONTENTION_ACTION = "grade_ship_contention"
REJECT_ACTION = "cut_reject_grade"


def load_scenario(path: Path | str | None = None) -> dict[str, Any]:
    return json.loads(Path(path or FIXTURE_PATH).read_text(encoding="utf-8"))


def plant_scenario(conn: sqlite3.Connection, sc: dict[str, Any] | None = None) -> dict[str, Any]:
    """在已种子化的库上植入「等外正式检 + 待发运卷盘」事故态。

    直接落 proof_tests(grade='等外', is_shadow=0)，模拟破断检台已判定等外的
    正式检定记录（等级词表外的旧闸只认『不合格』，正是本次错位根因）。
    幂等：同 test_code 已存在则跳过插入。
    """
    sc = sc or load_scenario()
    rp = sc["reject_proof"]
    reel_id = int(sc["scenario_reel"]["reel_id"])

    existing = conn.execute(
        "SELECT id FROM proof_tests WHERE test_code=?", (rp["test_code"],)
    ).fetchone()
    proof_id = existing["id"] if existing else None
    if proof_id is None:
        cur = conn.execute(
            "INSERT INTO proof_tests"
            "(test_code,reel_id,run_id,break_kn,elongation_pct,grade,status,is_shadow,"
            "created_at,operator) VALUES(?,?,?,?,?,?,?,?,?,?)",
            (
                rp["test_code"],
                int(rp["reel_id"]),
                int(rp["run_id"]),
                float(rp["break_kn"]),
                float(rp["elongation_pct"]),
                rp["grade"],
                rp.get("status", "正式"),
                int(rp.get("is_shadow", 0)),
                "2026-12-01T09:30:00Z",
                rp.get("operator", "proof-desk"),
            ),
        )
        proof_id = int(cur.lastrowid)
        conn.execute(
            "UPDATE reels SET status=? WHERE id=?",
            (sc.get("reel_status_after_verdict", "已检等外"), reel_id),
        )
        conn.execute(
            "INSERT INTO audit_log(at,actor,action,entity,detail) VALUES(?,?,?,?,?)",
            (
                "2026-12-01T09:31:00Z",
                rp.get("operator", "proof-desk"),
                "proof_formal",
                rp["test_code"],
                f"reel={reel_id} grade={rp['grade']} kn={rp['break_kn']}",
            ),
        )
    conn.commit()
    return {"proof_id": proof_id, "reel_id": reel_id, "grade": rp["grade"]}


def make_isolated_db(db_path: Path | str, sc: dict[str, Any] | None = None) -> sqlite3.Connection:
    """建库 + 种子 + 植入 f08 事故夹具，并把 ROPEYARD_DB 指向该库。"""
    db_path = Path(db_path)
    db_path.parent.mkdir(parents=True, exist_ok=True)
    os.environ["ROPEYARD_DB"] = str(db_path)
    from backend.db import bootstrap

    conn = bootstrap(db_path)
    plant_scenario(conn, sc)
    return conn


def formal_cut_count(conn: sqlite3.Connection, reel_id: int | None = None) -> int:
    if reel_id is None:
        return int(
            conn.execute("SELECT COUNT(*) c FROM cut_orders WHERE is_shadow=0").fetchone()["c"]
        )
    return int(
        conn.execute(
            "SELECT COUNT(*) c FROM cut_orders WHERE is_shadow=0 AND reel_id=?",
            (reel_id,),
        ).fetchone()["c"]
    )


def reel_residual(conn: sqlite3.Connection, reel_id: int) -> float:
    return float(conn.execute("SELECT residual_m FROM reels WHERE id=?", (reel_id,)).fetchone()["residual_m"])


def reel_grade(conn: sqlite3.Connection, reel_id: int) -> str | None:
    row = conn.execute(
        "SELECT grade FROM proof_tests WHERE reel_id=? AND is_shadow=0 ORDER BY id DESC LIMIT 1",
        (reel_id,),
    ).fetchone()
    return row["grade"] if row else None


def audit_actions(conn: sqlite3.Connection, action: str) -> list[dict[str, Any]]:
    return [
        dict(r)
        for r in conn.execute(
            "SELECT * FROM audit_log WHERE action=? ORDER BY id", (action,)
        ).fetchall()
    ]

"""裁切发运：正式扣减 vs 影子升正。

ropeyard-08 落库裁定（只走甲路径，禁混搭乙路径）：
  create_formal 把「等外拒发闸」与「正式发运插入」捆在同一数据库事务；
  先抢占位键「等级发运互斥」令牌，落败方只写 grade_ship_contention 争用痕；
  等外/不合格等级在事务内整笔回滚，cut_orders 正式区零新增、余长与等级栏不动，
  另写 cut_reject_grade 拒发审计痕。
"""
from __future__ import annotations

import sqlite3
import uuid
from datetime import datetime, timezone
from typing import Any

from backend import audit_svc, bay_svc, locks_svc, proof_svc, reel_svc
from backend.db import row_dict, rows_dict
from backend.rules import (
    RuleError,
    assert_cut_within_residual,
    assert_proof_grade_ok,
    is_shippable_grade,
)

CONTENTION_ACTION = "grade_ship_contention"
REJECT_GRADE_ACTION = "cut_reject_grade"


def _now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def list_orders(conn: sqlite3.Connection, include_shadow: bool = True) -> list[dict]:
    if include_shadow:
        return rows_dict(conn.execute("SELECT * FROM cut_orders ORDER BY id DESC").fetchall())
    return rows_dict(
        conn.execute("SELECT * FROM cut_orders WHERE is_shadow=0 ORDER BY id DESC").fetchall()
    )


def get_order(conn: sqlite3.Connection, order_id: int) -> dict | None:
    return row_dict(conn.execute("SELECT * FROM cut_orders WHERE id=?", (order_id,)).fetchone())


def _formal_proof_for_reel(conn: sqlite3.Connection, reel_id: int) -> dict | None:
    return row_dict(
        conn.execute(
            "SELECT * FROM proof_tests WHERE reel_id=? AND is_shadow=0",
            (reel_id,),
        ).fetchone()
    )


def _write_reject_trace(
    conn: sqlite3.Connection, actor: str, order_code: str, reel_id: int, grade: str | None, reason: str
) -> None:
    """等级拒发审计痕：独立短事务落库，不随业务事务回滚。"""
    audit_svc.write(
        conn,
        actor or "unknown",
        REJECT_GRADE_ACTION,
        order_code or f"reel-{reel_id}",
        f"reel={reel_id} grade={grade} reason={reason}",
    )
    conn.commit()


def _write_contention_trace(
    conn: sqlite3.Connection, actor: str, order_code: str, reel_id: int, holder: str, existing: str | None
) -> None:
    """落败方唯一允许的副作用：争用痕（审计），不写 formal、不改等级栏。"""
    audit_svc.write(
        conn,
        actor or holder,
        CONTENTION_ACTION,
        locks_svc.GRADE_SHIP_MUTEX_KEY,
        f"reel={reel_id} order={order_code} holder={holder} existing_holder={existing}",
    )
    conn.commit()


def create_formal(
    conn: sqlite3.Connection,
    order_code: str,
    reel_id: int,
    cut_m: float,
    dest: str,
    actor: str,
    note: str = "",
) -> dict:
    """路径甲（ropeyard-08 唯一裁定）：互斥令牌 + 同事务等级闸与正式发运插入。

    等外/不合格 → 事务回滚、正式发运区零新增；并发落败 → 仅记争用痕。
    """
    order_code = (order_code or "").strip()
    dest = (dest or "").strip()
    if not order_code:
        raise RuleError("发运单号不能为空")
    if not dest:
        raise RuleError("发运去向不能为空")

    # 读前快检（权威判定在事务内重做）
    reel = reel_svc.get_reel(conn, reel_id)
    assert_cut_within_residual(reel, cut_m)

    holder = f"{actor or 'anon'}:{uuid.uuid4().hex[:12]}"
    try:
        locks_svc.acquire_grade_ship_token(
            conn, holder, reason="正式发运等级闸", actor=actor
        )
    except locks_svc.GradeShipContention as e:
        _write_contention_trace(
            conn, actor, order_code, reel_id, holder, e.existing_holder
        )
        raise RuleError(
            "等级发运互斥争用落败：已有在途等级-发运请求持牌，"
            "本次双发仅记争用痕，未写正式发运、未改等级栏"
        ) from e

    oid: int | None = None
    try:
        # 甲路径：等级闸、余长扣减、卷盘状态、正式发运插入、成功审计捆同一事务
        conn.execute("BEGIN IMMEDIATE")
        try:
            proof = _formal_proof_for_reel(conn, reel_id)
            if not proof:
                raise RuleError("无正式破断检定，禁止裁切发运")
            grade = proof["grade"]
            assert_proof_grade_ok(grade)  # 等外/不合格在此整笔拒

            reel = reel_svc.get_reel(conn, reel_id)
            assert_cut_within_residual(reel, cut_m)
            left = float(reel["residual_m"]) - float(cut_m)  # type: ignore[index]
            conn.execute("UPDATE reels SET residual_m=? WHERE id=?", (left, reel_id))
            if left <= 0.01:
                conn.execute("UPDATE reels SET status=? WHERE id=?", ("已发运清空", reel_id))
                bay = reel.get("rack_bay") if reel else ""  # type: ignore[union-attr]
                if bay:
                    bay_svc.release_one(conn, bay)
                    conn.execute("UPDATE reels SET rack_bay='' WHERE id=?", (reel_id,))
            else:
                conn.execute("UPDATE reels SET status=? WHERE id=?", ("部分发运", reel_id))
            conn.execute(
                "INSERT INTO cut_orders(order_code,reel_id,cut_m,dest,status,is_shadow,created_at,operator,note) "
                "VALUES(?,?,?,?,?,?,?,?,?)",
                (
                    order_code,
                    reel_id,
                    float(cut_m),
                    dest,
                    "正式",
                    0,
                    _now(),
                    actor,
                    note or "",
                ),
            )
            oid = conn.execute("SELECT last_insert_rowid() AS i").fetchone()["i"]
            audit_svc.write(
                conn,
                actor,
                "cut_formal",
                order_code,
                f"reel={reel_id} cut={cut_m} left={left} grade={grade}",
            )
            conn.commit()
        except RuleError as rej:
            # 业务拒发（等外等级/余长不足/无检定）：整笔回滚，正式区零新增
            conn.rollback()
            grade_hint = None
            try:
                p = _formal_proof_for_reel(conn, reel_id)
                grade_hint = p["grade"] if p else None
            except sqlite3.Error:
                grade_hint = None
            _write_reject_trace(conn, actor, order_code, reel_id, grade_hint, str(rej))
            raise
        except Exception:
            # 任何落库异常同样整笔回滚，禁止扣余长与插单分裂
            conn.rollback()
            raise
    finally:
        locks_svc.release_grade_ship_token(conn, holder)
    return get_order(conn, oid)  # type: ignore[return-value]


def create_shadow(
    conn: sqlite3.Connection,
    order_code: str,
    reel_id: int,
    cut_m: float,
    dest: str,
    actor: str,
    note: str = "",
) -> dict:
    """路径乙：只写影子裁切单，不扣余长；升正时再扣。"""
    reel = reel_svc.get_reel(conn, reel_id)
    assert_cut_within_residual(reel, cut_m)
    try:
        conn.execute(
            "INSERT INTO cut_orders(order_code,reel_id,cut_m,dest,status,is_shadow,created_at,operator,note) "
            "VALUES(?,?,?,?,?,?,?,?,?)",
            (
                order_code.strip(),
                reel_id,
                float(cut_m),
                dest.strip(),
                "影子",
                1,
                _now(),
                actor,
                note or "",
            ),
        )
    except sqlite3.IntegrityError as e:
        raise RuleError("发运单号已存在") from e
    oid = conn.execute("SELECT last_insert_rowid() AS i").fetchone()["i"]
    audit_svc.write(conn, actor, "cut_shadow", order_code, f"reel={reel_id} cut={cut_m}")
    return get_order(conn, oid)  # type: ignore[return-value]


def promote_shadow(conn: sqlite3.Connection, order_id: int, actor: str) -> dict:
    order = get_order(conn, order_id)
    if not order or not int(order["is_shadow"]):
        raise RuleError("不是影子发运单")
    reel_id = int(order["reel_id"])
    reel = reel_svc.get_reel(conn, reel_id)
    assert_cut_within_residual(reel, float(order["cut_m"]))
    proof = _formal_proof_for_reel(conn, reel_id)
    if not proof:
        raise RuleError("升正前须有正式破断检定")
    assert_proof_grade_ok(proof["grade"])
    key = locks_svc.reel_lock_key(reel_id)
    locks_svc.acquire(conn, key, actor, "影子裁切升正")
    try:
        left = float(reel["residual_m"]) - float(order["cut_m"])  # type: ignore[index]
        conn.execute("UPDATE reels SET residual_m=? WHERE id=?", (left, reel_id))
        if left <= 0.01:
            conn.execute("UPDATE reels SET status=? WHERE id=?", ("已发运清空", reel_id))
            bay = reel.get("rack_bay") if reel else ""  # type: ignore[union-attr]
            if bay:
                bay_svc.release_one(conn, bay)
                conn.execute("UPDATE reels SET rack_bay='' WHERE id=?", (reel_id,))
        else:
            conn.execute("UPDATE reels SET status=? WHERE id=?", ("部分发运", reel_id))
        conn.execute(
            "UPDATE cut_orders SET is_shadow=0, status=? WHERE id=?",
            ("正式", order_id),
        )
        audit_svc.write(conn, actor, "cut_promote", order["order_code"], f"left={left}")
    finally:
        locks_svc.release(conn, key, actor)
    return get_order(conn, order_id)  # type: ignore[return-value]


def reel_readiness(conn: sqlite3.Connection) -> list[dict[str, Any]]:
    """每个卷盘的等级-发运就绪态（裁切发运页「可发齐套」唯一数据口径）。

    等外/不合格 → shippable/ready_complete=False、lamp=red；
    无正式检 → gray；合格且有余长 → green 可发齐套。
    """
    reels = reel_svc.list_reels(conn)
    proofs = proof_svc.list_tests(conn, include_shadow=False)
    latest_by_reel: dict[int, dict] = {}
    for p in sorted(proofs, key=lambda x: int(x["id"])):
        latest_by_reel[int(p["reel_id"])] = p

    out: list[dict[str, Any]] = []
    for r in reels:
        rid = int(r["id"])
        proof = latest_by_reel.get(rid)
        grade = proof["grade"] if proof else None
        grade_ok = is_shippable_grade(grade)
        residual = float(r["residual_m"])
        has_proof = proof is not None
        ready = bool(has_proof and grade_ok and residual > 1e-9)
        if not has_proof:
            state, lamp, reason = "no_proof", "gray", "无正式破断检定，暂不可发运"
        elif not grade_ok:
            state, lamp = "reject_grade", "red"
            reason = f"破断检判定「{grade}」，等外/不合格卷盘禁止落正式发运"
        elif residual <= 1e-9:
            state, lamp, reason = "empty", "gray", "余长已清空，不可再裁"
        else:
            state, lamp, reason = "ready", "green", f"等级「{grade}」合格，可发齐套"
        out.append(
            {
                "reel_id": rid,
                "reel_code": r["reel_code"],
                "run_id": int(r["run_id"]),
                "residual_m": residual,
                "status": r.get("status") or "",
                "rack_bay": r.get("rack_bay") or "",
                "proof_code": proof["test_code"] if proof else None,
                "grade": grade,
                "formal_proof": has_proof,
                "grade_ok": grade_ok,
                "shippable": bool(has_proof and grade_ok),
                "ready_complete": ready,
                "state": state,
                "lamp": lamp,
                "reason": reason,
            }
        )
    return out


def desk(conn: sqlite3.Connection) -> dict[str, Any]:
    orders = list_orders(conn)
    readiness = reel_readiness(conn)
    return {
        "formal": [o for o in orders if not int(o["is_shadow"])],
        "shadow": [o for o in orders if int(o["is_shadow"])],
        "total_cut_m": round(
            sum(float(o["cut_m"]) for o in orders if not int(o["is_shadow"])), 2
        ),
        "reel_readiness": readiness,
        "readiness_by_reel": {str(r["reel_id"]): r for r in readiness},
        "ready_reel_count": sum(1 for r in readiness if r["ready_complete"]),
        "blocked_reels": [r for r in readiness if r["state"] == "reject_grade"],
    }

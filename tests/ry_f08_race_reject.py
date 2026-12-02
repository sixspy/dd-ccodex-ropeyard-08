"""ropeyard-08 · 争用失败测：占位键「等级发运互斥」无令牌双发则维持失败。

并发段另起，与甲/乙落库裁定分离：
  - 占位键固定为「等级发运互斥」（backend.locks_svc.GRADE_SHIP_MUTEX_KEY）；
  - 同一等外卷盘的并发双发，靠该令牌串行/互斥；
  - 落败方只写一条 grade_ship_contention 争用痕（审计），
    绝不新增 formal 发运行、绝不改等级栏/卷盘状态；
  - 正式发运与等级栏禁止双改。

修复前现状（应见红）：不存在「等级发运互斥」键与争用痕；等级闸不认等外，
两个并发请求都会把等外单落进 cut_orders（双发双写）。
"""
from __future__ import annotations

import os
import threading
from pathlib import Path

import pytest

from backend import cutship_svc, locks_svc
from backend.db import connect
from backend.rules import RuleError
from ry_f08_common import (
    CONTENTION_ACTION,
    audit_actions,
    formal_cut_count,
    reel_grade,
    reel_residual,
)

REEL_DW = 2


def test_mutex_placeholder_key_is_pinned():
    """占位键必须逐字钉死为「等级发运互斥」。"""
    assert locks_svc.GRADE_SHIP_MUTEX_KEY == "等级发运互斥"
    assert locks_svc.grade_ship_mutex_key() == "等级发运互斥"


def test_token_atomic_acquire_single_holder(f08_conn):
    """同一占位键令牌：第二持有者必须被拒，且持有者可释放。"""
    tok_a = "race-holder-A"
    row = locks_svc.acquire_grade_ship_token(f08_conn, tok_a, actor="setup")
    assert row["lock_key"] == "等级发运互斥"
    assert row["holder"] == tok_a

    other = connect(Path(os.environ["ROPEYARD_DB"]))
    try:
        with pytest.raises(locks_svc.GradeShipContention):
            locks_svc.acquire_grade_ship_token(other, "race-holder-B", actor="racer-B")
    finally:
        other.close()

    locks_svc.release_grade_ship_token(f08_conn, tok_a)
    left = f08_conn.execute(
        "SELECT COUNT(*) c FROM yard_locks WHERE lock_key=?",
        (locks_svc.GRADE_SHIP_MUTEX_KEY,),
    ).fetchone()["c"]
    assert left == 0


def test_loser_records_only_contention_trace_no_business_write(f08_conn):
    """确定性争用：赢家持令牌在途时，落败方发起等外正式发运 → 只落争用痕。"""
    # 模拟赢家已抢占「等级发运互斥」令牌且尚未释放
    f08_conn.execute(
        "INSERT INTO yard_locks(lock_key,holder,reason,created_at) "
        "VALUES(?,?,?,?)",
        (locks_svc.GRADE_SHIP_MUTEX_KEY, "winner-inflight", "等级发运互斥", "2026-12-02T08:00:00Z"),
    )
    f08_conn.commit()

    loser_conn = connect(Path(os.environ["ROPEYARD_DB"]))
    try:
        with pytest.raises(RuleError) as ei:
            cutship_svc.create_formal(
                loser_conn, "CUT-F08-RACE-LOSER", REEL_DW, 10.0, "码头", "racer-B"
            )
        assert "互斥" in str(ei.value) or "争用" in str(ei.value)
    finally:
        loser_conn.close()

    # 落败方只记争用痕
    traces = audit_actions(f08_conn, CONTENTION_ACTION)
    assert len(traces) >= 1, "落败方必须留下 grade_ship_contention 争用痕"
    assert any("等级发运互斥" in (t["entity"] or "") for t in traces)
    # 无任何正式发运写入、等级栏与余长不变
    assert formal_cut_count(f08_conn, REEL_DW) == 0
    assert f08_conn.execute(
        "SELECT COUNT(*) c FROM cut_orders WHERE order_code='CUT-F08-RACE-LOSER'"
    ).fetchone()["c"] == 0
    assert reel_residual(f08_conn, REEL_DW) == 200.0
    assert reel_grade(f08_conn, REEL_DW) == "等外"
    # 令牌仍归赢家，落败方不得误删
    holder = f08_conn.execute(
        "SELECT holder FROM yard_locks WHERE lock_key=?",
        (locks_svc.GRADE_SHIP_MUTEX_KEY,),
    ).fetchone()["holder"]
    assert holder == "winner-inflight"

    f08_conn.execute(
        "DELETE FROM yard_locks WHERE lock_key=? AND holder='winner-inflight'",
        (locks_svc.GRADE_SHIP_MUTEX_KEY,),
    )
    f08_conn.commit()


def test_concurrent_double_send_dengwai_never_double_writes(f08_conn):
    """真并发双请求（两线程各持连接 + 屏障齐发）：等外卷盘 formal 零新增。"""
    db_path = Path(os.environ["ROPEYARD_DB"])
    barrier = threading.Barrier(2)
    outcomes: list[Exception | None] = [None, None]
    codes = ["CUT-F08-RACE-A", "CUT-F08-RACE-B"]
    actors = ["racer-A", "racer-B"]

    def worker(idx: int) -> None:
        conn = connect(db_path)
        try:
            barrier.wait(timeout=10)
            try:
                cutship_svc.create_formal(
                    conn, codes[idx], REEL_DW, 20.0, "码头", actors[idx]
                )
                conn.commit()
                outcomes[idx] = None
            except RuleError as e:
                conn.rollback()
                outcomes[idx] = e
            except Exception as e:  # noqa: BLE001 - 记录任何并发异常以便断言
                conn.rollback()
                outcomes[idx] = e
        finally:
            conn.close()

    threads = [threading.Thread(target=worker, args=(i,)) for i in range(2)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=30)
        assert not t.is_alive(), "并发工作线程超时未结束"

    # 双发均不得成功落正式单
    assert all(o is not None for o in outcomes), f"存在并发请求意外成功: {outcomes}"
    assert all(isinstance(o, RuleError) for o in outcomes), outcomes
    reader = connect(db_path)
    try:
        assert formal_cut_count(reader, REEL_DW) == 0
        for code in codes:
            assert reader.execute(
                "SELECT COUNT(*) c FROM cut_orders WHERE order_code=?", (code,)
            ).fetchone()["c"] == 0
        assert reel_residual(reader, REEL_DW) == 200.0
        assert reel_grade(reader, REEL_DW) == "等外"
        # 临界区结束后占位令牌必须释放干净
        assert reader.execute(
            "SELECT COUNT(*) c FROM yard_locks WHERE lock_key=?",
            (locks_svc.GRADE_SHIP_MUTEX_KEY,),
        ).fetchone()["c"] == 0
    finally:
        reader.close()


def test_concurrent_double_send_qualified_single_effect(f08_conn, monkeypatch):
    """合格卷盘并发双发：令牌互斥保证至多一笔正式发运生效、余长只扣一次。

    用 monkeypatch 在令牌获取成功后插一道闸门，确保两请求真实撞在同一令牌上，
    确定性地验证「一胜一败、败者只记争用痕」。
    """
    db_path = Path(os.environ["ROPEYARD_DB"])
    gate = threading.Event()
    winner_entered = threading.Event()
    real_acquire = locks_svc.acquire_grade_ship_token

    def gated_acquire(conn, holder, reason="", actor=""):
        row = real_acquire(conn, holder, reason=reason, actor=actor)
        # 仅第一个（赢家）放行到业务临界区前等待，制造在途令牌窗口
        if not winner_entered.is_set():
            winner_entered.set()
            gate.wait(timeout=10)
        return row

    monkeypatch.setattr(cutship_svc.locks_svc, "acquire_grade_ship_token", gated_acquire)

    results: dict[str, object] = {}

    def winner():
        conn = connect(db_path)
        try:
            try:
                item = cutship_svc.create_formal(
                    conn, "CUT-F08-RACE-OK-W", 1, 120.0, "合格码头", "racer-W"
                )
                conn.commit()
                results["winner"] = item["order_code"]
            except Exception as e:  # noqa: BLE001
                conn.rollback()
                results["winner_err"] = repr(e)
        finally:
            conn.close()

    def loser():
        winner_entered.wait(timeout=10)
        conn = connect(db_path)
        try:
            try:
                cutship_svc.create_formal(
                    conn, "CUT-F08-RACE-OK-L", 1, 120.0, "合格码头", "racer-L"
                )
                conn.commit()
                results["loser"] = "unexpected-success"
            except RuleError as e:
                conn.rollback()
                results["loser_err"] = str(e)
        finally:
            conn.close()

    tw = threading.Thread(target=winner)
    tl = threading.Thread(target=loser)
    tw.start()
    assert winner_entered.wait(timeout=10)
    tl.start()
    # 给落败方一点时间撞令牌，再放开赢家闸门
    threading.Event().wait(0.3)
    gate.set()
    tw.join(timeout=30)
    tl.join(timeout=30)
    assert not tw.is_alive() and not tl.is_alive()

    reader = connect(db_path)
    try:
        w = reader.execute(
            "SELECT COUNT(*) c FROM cut_orders WHERE order_code='CUT-F08-RACE-OK-W' AND is_shadow=0"
        ).fetchone()["c"]
        l = reader.execute(
            "SELECT COUNT(*) c FROM cut_orders WHERE order_code='CUT-F08-RACE-OK-L' AND is_shadow=0"
        ).fetchone()["c"]
        assert w + l == 1, f"并发双发必须只落一笔: winner={w} loser={l} results={results}"
        # 余长只扣一次 120：2800 - 120 = 2680
        assert reel_residual(reader, 1) == 2680.0
        traces = [
            r for r in reader.execute(
                "SELECT * FROM audit_log WHERE action=? ORDER BY id", (CONTENTION_ACTION,)
            ).fetchall()
        ]
        assert len(traces) >= 1, "落败方必须有争用痕"
    finally:
        reader.close()

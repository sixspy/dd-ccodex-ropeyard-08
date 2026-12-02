#!/usr/bin/env python3
"""ropeyard-08 · 并发双请求脚本：等级发运互斥「等级发运互斥」。

用途：对运行中的 ropeyard 服务（默认 http://127.0.0.1:12840）并发发起两笔
「等外检卷盘 REEL-2401-B」正式发运请求，验证：
  1. 等外等级闸在甲路径事务内拒发，formal 发运行对该卷盘零新增；
  2. 占位键「等级发运互斥」令牌仲裁并发，落败方只留 grade_ship_contention 争用痕；
  3. 等级栏（proof_tests.grade）与卷盘余长不被双改。

脚本先用夹具 fixtures/ry_f08_reject_grade.json 把「等外检却正式发运」场景
幂等植入目标库（默认 $ROPEYARD_DB 或仓库 data/ropeyard.db），再走真实 HTTP
双请求。仅用标准库（urllib + sqlite3 + threading），可直接运行：

    python3 scripts/race_ry_f08_reject.py \
        --base-url http://127.0.0.1:12840 --db /tmp/f08_race/race.db

退出码 0 = 互斥/拒发 invariant 成立；1 = 事故复现（等外被落正式发运/双写）。
"""
from __future__ import annotations

import argparse
import json
import sqlite3
import threading
import urllib.request
import urllib.error
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
FIXTURE = ROOT / "fixtures" / "ry_f08_reject_grade.json"
MUTEX_KEY = "等级发运互斥"


def load_scenario() -> dict:
    return json.loads(FIXTURE.read_text(encoding="utf-8"))


def plant_fixture(db_path: Path, sc: dict) -> None:
    """幂等植入等外正式检 + 卷盘状态（与 tests/ry_f08_common.py 同口径）。"""
    db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(db_path))
    conn.row_factory = sqlite3.Row
    try:
        rp = sc["reject_proof"]
        reel_id = int(sc["scenario_reel"]["reel_id"])
        exists = conn.execute(
            "SELECT id FROM proof_tests WHERE test_code=?", (rp["test_code"],)
        ).fetchone()
        if not exists:
            conn.execute(
                "INSERT INTO proof_tests"
                "(test_code,reel_id,run_id,break_kn,elongation_pct,grade,status,is_shadow,"
                "created_at,operator) VALUES(?,?,?,?,?,?,?,?,?,?)",
                (
                    rp["test_code"], int(rp["reel_id"]), int(rp["run_id"]),
                    float(rp["break_kn"]), float(rp["elongation_pct"]),
                    rp["grade"], rp.get("status", "正式"), int(rp.get("is_shadow", 0)),
                    "2026-12-01T09:30:00Z", rp.get("operator", "proof-desk"),
                ),
            )
            conn.execute("UPDATE reels SET status=? WHERE id=?",
                        (sc.get("reel_status_after_verdict", "已检等外"), reel_id))
            conn.execute(
                "INSERT INTO audit_log(at,actor,action,entity,detail) VALUES(?,?,?,?,?)",
                ("2026-12-01T09:31:00Z", rp.get("operator", "proof-desk"),
                 "proof_formal", rp["test_code"],
                 f"reel={reel_id} grade={rp['grade']} kn={rp['break_kn']}"),
            )
            conn.commit()
            print(f"[fixture] 已植入等外检 {rp['test_code']} grade={rp['grade']} -> reel {reel_id}")
        else:
            print(f"[fixture] 等外检 {rp['test_code']} 已存在，跳过植入")
    finally:
        conn.close()


def http_json(method: str, url: str, token: str = "", body: dict | None = None, timeout: float = 15):
    data = json.dumps(body).encode("utf-8") if body is not None else None
    req = urllib.request.Request(url, data=data, method=method)
    req.add_header("Content-Type", "application/json")
    if token:
        req.add_header("X-Token", token)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return resp.status, json.loads(resp.read().decode("utf-8") or "{}")
    except urllib.error.HTTPError as e:
        try:
            payload = json.loads(e.read().decode("utf-8") or "{}")
        except json.JSONDecodeError:
            payload = {}
        return e.code, payload


def main() -> int:
    ap = argparse.ArgumentParser(description="ropeyard-08 等级发运互斥并发双请求")
    ap.add_argument("--base-url", default="http://127.0.0.1:12840")
    ap.add_argument("--db", default="", help="服务使用的 SQLite 路径（默认 $ROPEYARD_DB 或仓库 data/ropeyard.db）")
    ap.add_argument("--username", default="foreman")
    ap.add_argument("--password", default="rope-demo")
    ap.add_argument("--timeout", type=float, default=20.0)
    args = ap.parse_args()

    sc = load_scenario()
    db_path = Path(args.db) if args.db else Path(__import__("os").environ.get(
        "ROPEYARD_DB", str(ROOT / "data" / "ropeyard.db")))
    reel_id = int(sc["scenario_reel"]["reel_id"])
    attempts = sc["race_attempts"]

    print("=" * 72)
    print(f"ropeyard-08 并发双请求 · 夹具「{sc['fixture_name']}」")
    print(f"base_url = {args.base_url}  db = {db_path}  mutex_key = {MUTEX_KEY!r}")
    print("=" * 72)

    plant_fixture(db_path, sc)

    status, login = http_json("POST", f"{args.base_url}/api/login",
                              body={"username": args.username, "password": args.password},
                              timeout=args.timeout)
    if status != 200 or not login.get("token"):
        print(f"[FATAL] 登录失败 status={status} body={login}")
        return 2
    token = login["token"]
    print(f"[login] {login.get('user', {}).get('username')} ok")

    barrier = threading.Barrier(2)

    def fire(attempt: dict) -> dict:
        barrier.wait(timeout=10)
        code = attempt["order_code"]
        st, payload = http_json(
            "POST", f"{args.base_url}/api/cut/orders", token=token,
            body={
                "order_code": code,
                "reel_id": reel_id,
                "cut_m": float(sc["ship_attempt"]["cut_m"]),
                "dest": sc["ship_attempt"]["dest"],
                "note": "race_ry_f08_reject 并发双发",
                "mode": "formal",
            },
            timeout=args.timeout,
        )
        return {"code": code, "actor": attempt["actor"], "status": st, "body": payload}

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(fire, attempts))

    print("-" * 72)
    for r in results:
        item = (r["body"] or {}).get("item") or {}
        err = (r["body"] or {}).get("error", "")
        print(f"[双发] {r['code']} actor={r['actor']} HTTP {r['status']} "
              f"is_shadow={item.get('is_shadow')} id={item.get('id')} "
              f"error={err[:80]}")

    desk_st, desk = http_json("GET", f"{args.base_url}/api/cut/desk", token=token, timeout=args.timeout)
    formal = (desk.get("data") or {}).get("formal") or []
    reel_formal = [o for o in formal if int(o["reel_id"]) == reel_id]
    race_codes = {a["order_code"] for a in attempts}
    landed_race = [o for o in formal if o["order_code"] in race_codes]
    readiness = {int(r["reel_id"]): r for r in (desk.get("data") or {}).get("reel_readiness", [])}
    rd = readiness.get(reel_id, {})

    cont_st, cont = http_json("GET", f"{args.base_url}/api/audit?action=grade_ship_contention",
                              token=token, timeout=args.timeout)
    rej_st, rej = http_json("GET", f"{args.base_url}/api/audit?action=cut_reject_grade",
                            token=token, timeout=args.timeout)
    contention_rows = (cont.get("items") or [])
    reject_rows = (rej.get("items") or [])

    print("-" * 72)
    print(f"[对账] /api/cut/desk HTTP {desk_st}；卷盘 {reel_id} 正式单数={len(reel_formal)} "
          f"race 单号落正式区={len(landed_race)}")
    print(f"[就绪] reel {reel_id} grade={rd.get('grade')} shippable={rd.get('shippable')} "
          f"ready_complete={rd.get('ready_complete')} lamp={rd.get('lamp')} reason={rd.get('reason')}")
    print(f"[争用痕] grade_ship_contention 条数={len(contention_rows)}")
    for a in contention_rows[:4]:
        print(f"    - {a.get('at')} {a.get('actor')} {a.get('entity')} :: {a.get('detail')}")
    print(f"[拒发痕] cut_reject_grade 条数={len(reject_rows)}")
    for a in reject_rows[:4]:
        print(f"    - {a.get('at')} {a.get('actor')} {a.get('entity')} :: {a.get('detail')}")

    # 直接核库：等级栏与余长未被双改
    db = sqlite3.connect(str(db_path))
    db.row_factory = sqlite3.Row
    try:
        grade_row = db.execute(
            "SELECT grade FROM proof_tests WHERE test_code=?", (sc["reject_proof"]["test_code"],)
        ).fetchone()
        residual = db.execute("SELECT residual_m FROM reels WHERE id=?", (reel_id,)).fetchone()["residual_m"]
        formal_cnt = db.execute(
            "SELECT COUNT(*) c FROM cut_orders WHERE reel_id=? AND is_shadow=0", (reel_id,)
        ).fetchone()["c"]
        mutex_left = db.execute(
            "SELECT COUNT(*) c FROM yard_locks WHERE lock_key=?", (MUTEX_KEY,)
        ).fetchone()["c"]
    finally:
        db.close()
    print("-" * 72)
    print(f"[落库] grade={grade_row['grade'] if grade_row else None}（期望 等外） "
          f"residual={residual}（期望 {sc['scenario_reel']['residual_m_before']}） "
          f"formal_rows_reel={formal_cnt}（期望 0） mutex_token_left={mutex_left}（期望 0）")

    ok = (
        all(r["status"] == 400 for r in results)
        and not landed_race
        and len(reel_formal) == 0
        and formal_cnt == 0
        and (grade_row is not None and grade_row["grade"] == "等外")
        and abs(float(residual) - float(sc["scenario_reel"]["residual_m_before"])) < 1e-9
        and mutex_left == 0
        and rd.get("ready_complete") is False
    )
    print("=" * 72)
    if ok:
        print("RACE_VERDICT=PASS  等级发运互斥生效：等外双发零正式新增，落败方仅争用痕，等级/余长未双改。")
        return 0
    print("RACE_VERDICT=FAIL  事故复现：等外卷盘出现正式发运或等级/余长被改！")
    return 1


if __name__ == "__main__":
    raise SystemExit(main())

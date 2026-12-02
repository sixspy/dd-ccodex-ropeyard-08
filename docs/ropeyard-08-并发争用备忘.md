# ropeyard-08 · 并发争用备忘：占位键「等级发运互斥」

> 本文件是 ropeyard-08 **并发段**的独立记录，按题面要求不写入《落库裁定册》
> 正文。落库路径裁定（甲路径）见 `docs/ropeyard-08-落库裁定册.md`。

## 1. 占位键

- 键名逐字钉死：**`等级发运互斥`**
  （`backend.locks_svc.GRADE_SHIP_MUTEX_KEY` / `grade_ship_mutex_key()`）。
- 落表：复用 `yard_locks(lock_key UNIQUE, holder, reason, created_at)`。
- 不按卷盘分片、不引入第二把业务锁：本枪要护的是「等级栏判定 + 正式发运
  落库」这一整段临界区，全局占位键保证同一时刻只有一个持牌者，避免
  等级栏与发运行被两个并发请求各改一半。

## 2. 令牌协议（`locks_svc.acquire_grade_ship_token` / `release_grade_ship_token`）

1. 持牌方生成一次性 `holder = "<actor>:<uuid12>"`；
2. `INSERT INTO yard_locks ... lock_key='等级发运互斥'` 成功后立即
   `commit`——令牌跨连接/跨请求可见，UNIQUE 键是原子仲裁点；
3. 若键已被他人持有（`IntegrityError`）：回滚失败语句、重读 existing holder，
   抛 `GradeShipContention(key, holder, existing_holder)`；
4. 持牌方在甲路径事务（`BEGIN IMMEDIATE`：等级闸 → 余长 → reel →
   cut_orders → 审计）结束后，`finally` 中按 `lock_key + holder` 只删自己的牌；
5. `db.connect` 设置 `PRAGMA busy_timeout=8000`，跨连接写锁冲突先等待，
   再由 UNIQUE 键判定胜负，避免裸 `SQLITE_BUSY` 误判。

HTTP 写端点 `POST /api/cut/orders` 每请求使用独立连接（`app.api_cut_create`），
因此 `scripts/race_ry_f08_reject.py` 的真实 HTTP 双请求与 pytest 中的
多线程多连接测试走的是同一套数据库级仲裁。

## 3. 落败方行为（铁律）

- **只记争用痕**：写一条 `audit_log(action='grade_ship_contention',
  entity='等级发运互斥', detail='reel=.. order=.. holder=.. existing_holder=..')`
  并独立提交；
- 不插入 `cut_orders`（正式区/影子区都不写）；
- 不 `UPDATE reels`（余长、状态、货位不动）；
- 不写 `proof_tests`（等级栏不改）；
- 不释放赢家的令牌（DELETE 带自己的 holder 条件，未持牌时匹配 0 行）；
- 向调用方抛 `RuleError`（HTTP 400，文案含「等级发运互斥争用落败」），
  前端把错误原样上屏，不做假绿。

赢家若随后在事务内撞上等外等级闸：业务事务整笔回滚（formal 零新增），
另写 `cut_reject_grade` 拒发痕，再释放令牌。因此等外卷盘的并发双发
终态恒为：**formal 行 0、等级仍「等外」、余长不变、令牌清零**；
其中一个请求可能是「争用落败」、另一个是「等级拒发」，两类痕都可在
审计页/`/api/audit` 检索。

## 4. 验证

- `tests/ry_f08_race_reject.py`（5 测，全绿）：
  - 占位键逐字断言；令牌原子单持有者；
  - 确定性持牌落败：落败方仅一条 `grade_ship_contention`，业务零写、
    赢家令牌不被误删；
  - 屏障齐发的真线程双连接等外双发：两请求均 `RuleError`、
    formal 零新增、余长/等级不变、令牌无残留；
  - monkeypatch 闸门制造真实在途令牌窗口的合格卷盘双发：
    恰一笔正式单生效、余长只扣一次、落败方有争用痕。
- `scripts/race_ry_f08_reject.py`：对活服务并发双请求 + 核库 + 审计痕
  输出 `RACE_VERDICT=PASS/FAIL`，退出码即闸。
- 改前红灯证据：`/tmp/f08_evidence/red_run_1.log` 中
  `test_concurrent_double_send_dengwai_never_double_writes` 因
  `outcomes=[None, None]`（双发双成功）而失败。

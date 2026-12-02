# ropeyard-08 · 落库裁定册：等外检想发运，等级闸怎么落库

- 题号：**ropeyard-08**（短尾 08 等外拒）
- 能力主链（钉死）：**破断检等外禁落正式发运**
- 领域垂类：其它垂类 · 缆绳索具捻制破断（细项：缆绳 / 索具 / 捻制 / 破断检定）
- 工段签入（班次排班 `schedule_svc` / `shift_roster`）：**维持现网，本轮不改**
- 裁定状态：**已裁定 · 只走甲路径，禁止混搭乙路径，当轮禁旁门**
- 配套红测（pytest 挂红为闸，红后才准改）：
  - `tests/ry_f08_reject_grade.py`（失败测甲：等外等级仍抬升 formal 发运行数）
  - `tests/ry_f08_mirage_reject.py`（失败测乙：裁切发运页把等外误标可发齐套 / 对账假绿）
  - `tests/ry_f08_race_reject.py`（争用失败测：等级发运互斥无令牌双发）
- 并发双请求脚本：`scripts/race_ry_f08_reject.py`

---

## 1. 事故复现（夹具「等外检却正式发运」）

夹具事实来源：`fixtures/ry_f08_reject_grade.json` + `tests/ry_f08_common.py`。

在母仓种子库上构造同一事故态：

- 卷盘 `REEL-2401-B`（`reels.id=2`，属已结批机次 `RUN-2401`）；
- 破断检台已出**正式**检定 `PRF-F08-DENGWAI`：破断 21.5 kN / 伸长 19.8%，
  **等级栏 = 「等外」**（`proof_tests.grade='等外', is_shadow=0`）；
- 裁切台对该卷盘发起正式发运 `CUT-F08-DW-01`（50 m，去向码头）。

改前红灯证据（`/tmp/f08_evidence/red_run_1.log`，17 failed / 2 passed）：

- 写口：`POST /api/cut/orders` 对等外卷盘返回 **HTTP 200** 并落正式单
  `{"order_code":"CUT-F08-DW-HTTP","reel_id":2,"status":"正式","is_shadow":0}`；
  服务层 `create_formal` 不抛错，`cut_orders` formal 行数抬升、余长被扣。
- 页面/对账口：`/api/cut/desk` 只有 `formal/shadow/total_cut_m`，无等级就绪态；
  裁切页下拉只显卷盘号与余长，破断检台页用 `grade==='不合格'?'bad':'ok'`
  渲染，**「等外」被画成绿色 ok 签**；`reports_svc` 无等级-发运对账。
- 并发口：两线程并发双发 `[None, None]`——两笔等外正式单双双落库（双写）。

根因（两处同构假绿，不是一个成功字问题）：

1. **等级词表口径缺口**：`rules.assert_proof_grade_ok` 与
   `domain_ref.explain_grade.pass_ship` 都用「不等于字面量『不合格』」判定，
   现场正式等级「等外」不在拦截集合，被误判可发；`proof_svc` 还据此把卷盘
   状态翻成「已检合格」。
2. **落库闸位置错误**：等级判定与正式发运插入之间没有「同一事务 + 互斥令牌」
   的捆绑；读模型/页面/对账又没有等级就绪口径，形成写口与读口双重假绿。

> 盯点始终落在「**等外等级** 与 **发运成功** 错位」，因此禁止只改裁切页
> 成功提示字；本轮联改后端闸口、对账读模型、两个页面与并发段（见第 5 节）。

---

## 2. 备择路径与裁定

题面给出两条落库路径，**只能走其中一路，禁止混搭**：

| 路径 | 机制 | 等外意图的去向 | 升正/改判 |
| --- | --- | --- | --- |
| **甲（本枪裁定采用）** | 等外拒发闸与正式发运插入捆**同一数据库事务**；闸不过则整笔回滚 | **正式发运区零新增**，请求 400 | 本轮不提供「等外→改判合格→迁入」流程 |
| 乙（本轮禁用） | 等外意图先入**影子发运匣**，正式发运升正前不动；改判合格后原子迁入 | 落 `cut_orders(is_shadow=1)` 影子区 | 依赖改判合格 + 影子升正原子迁移 |

**裁定：采用甲路径。** 理由：

- 能力主链钉的是「**等外禁落正式发运**」——语义是硬拒发，不是暂存待迁；
  甲路径在事务边界内保证「等外则正式发运区零新增」，与失败测甲的断言
  （formal 行数不抬升）逐字对应。
- 乙路径会让等外意图进入发运域影子表，若再与既有通用影子单/升正通道混用，
  会出现「等外影子单被另一路升正」的旁门；题面明确「本枪锁死当轮禁旁门」。
- 系统既有的**通用**影子裁切（`mode=shadow`，面向「暂无正式检」的草案）
  保留现网能力，但 `promote_shadow` 与正式写共用同一 fail-closed 等级闸：
  等外影子单升正同样整笔拒（`test_shadow_mode_is_not_a_side_door_for_dengwai`
  钉死此边界）。这不是为等外开乙路径，而是保证所有升正口不过等级闸。

---

## 3. 甲路径落库规格（本轮实现口径）

### 3.1 等级政策（fail-closed 白名单）

`backend/rules.py` 新增唯一口径：

- `SHIPPABLE_GRADES = ("特级", "一级", "合格")`；
- `is_shippable_grade(grade)`：仅白名单返回 True；`等外 / 不合格 / 未知 / 空`
  一律 False；
- `assert_proof_grade_ok(grade)` 对非白名单抛 `RuleError`，信息点名等级
  （「破断检等级为『等外』，等外/不合格卷盘禁止落正式发运单」）。

写闸（`cutship_svc.create_formal`、`promote_shadow`）、参考解释
（`domain_ref.explain_grade.pass_ship`）、卷盘状态映射
（`proof_svc.reel_status_for_grade`：等外→`已检等外`，不再混入已检合格）、
页面标签（`proof_desk.gradeTagClass` / `cut_ship` 就绪灯）全部复用同一口径，
消除「`grade != '不合格'`」同构假绿。

### 3.2 事务边界（甲路径核心）

`cutship_svc.create_formal` 对每笔正式发运：

1. 读卷盘/正式检定做前置快检（权威判定在事务内重做）；
2. 抢占位键「等级发运互斥」令牌（协议见并发另册）；
3. `BEGIN IMMEDIATE` 开启单一写事务，事务内依次：
   - 重读正式检定并执行 `assert_proof_grade_ok`（**等外在此拒**）；
   - 重读卷盘并校验裁切 ≤ 余长；
   - 更新 `reels.residual_m` / 状态 / 货位占用；
   - 插入 `cut_orders(status='正式', is_shadow=0)`；
   - 写 `audit_log(action='cut_formal')`；
   - `COMMIT`。
4. 任一 `RuleError`（等外等级、余长不足、无检定）或其它异常：
   `ROLLBACK` 整笔撤销——**正式发运区零新增、余长不扣、卷盘状态/货位不动**；
   随后以独立短事务写 `audit_log(action='cut_reject_grade')` 拒发痕
   （审计痕不随业务事务回滚），再原样抛出（HTTP 层映射 400）。
5. `finally` 只释放本请求持有的令牌。

端点 `POST /api/cut/orders`（`app.py`）对发运写路径改用**每请求独立
SQLite 连接**（`db.connect(db_path())`，`busy_timeout=8000`），
使并发请求在数据库层真正竞争同一令牌与写锁；其余端点与工段签入维持原
全局连接/现网行为。

### 3.3 读模型与对账（读口假绿收口）

- `cutship_svc.desk` 新增 `reel_readiness`：每卷盘
  `{grade, grade_ok, formal_proof, shippable, ready_complete, lamp, state, reason}`；
  等外卷盘 `ready_complete=false, shippable=false, lamp='red'`，
  合格卷盘 `true/green`。
- `reports_svc.grade_ship_reconcile` 逐笔正式检定配对正式发运单：
  非可发等级却存在正式单 → `grade_ship_mismatch` 违规；
  `dashboard` 新增 `rejected_grade_proofs / grade_ship_violations /
  grade_ship_alerts / blocked_reels`，总览页据此显示红色错位告警，
  不再只报「正式发运 N 笔」的成功数。
- 裁切发运页接入就绪表：卷盘下拉带等级与可发/禁发标记、选中即显等级灯
  判定条、新增「卷盘等级就绪·可发齐套」表、正式发运表新增「等级对账」列；
  历史已落库的等外错位单亮「等级发运错位·等外禁发」红签而非成功灯。
- 破断检台页等级签统一 `gradeTagClass`，等外亮 `bad` 红签并附
  「等外/不合格·禁发」；手册页「破断分级」与检定提示补入等外禁发口径。

### 3.4 不变量验收（与红测逐条对应）

- 等外尝试后 `cut_orders` 中该卷盘 formal 行数 delta = 0、单号不存在；
- `reels.residual_m` 保持 200.0、`grade` 保持「等外」、卷盘状态不翻合格；
- HTTP 400 且 error 点名等外；总览 `formal_cuts` 不抬升；
- 合格特级卷盘正式发运主链照常扣余长落单（回归保护）；
- 等外影子单升正被同一闸拒绝，影子不升正、正式区零新增（乙旁门封死）；
- 全量 `pytest`：26 passed（19 个 f08 枪测 + 7 个母仓冒烟）。

---

## 4. 验证留痕

- 红灯：`/tmp/f08_evidence/red_run_1.log`（改前 17 failed / 2 passed，
  含等外 HTTP 200 落单 `CUT-F08-DW-HTTP` 与并发双发 `outcomes=[None, None]`
  双成功证据）。
- 绿灯：`/tmp/f08_evidence/green_run_1.log`（三文件 19 passed）、
  `/tmp/f08_evidence/final_gate_three.log`（题面三文件复跑 19 passed）、
  `/tmp/f08_evidence/final_gate_all.log`（裸 `pytest` 26 passed；
  `pytest.ini` 已把 `ry_f08_*.py` 纳入收集）。
- 真实服务并发脚本：`/tmp/f08_evidence/race_live.log`
  （`scripts/race_ry_f08_reject.py` 对 127.0.0.1:12840 真实 HTTP 双发，
  `RACE_VERDICT=PASS`、退出码 0：双 400 点名等外、reel2 formal=0、
  grade=等外、residual=200、令牌清零）。
- 五页巡页（按 总览→破断检台→裁切发运→手册→纱锭配组 顺序，另加审计页）：
  - HTTP 顺序巡检：`/tmp/f08_evidence/http_page_walk.log`（五页 HTML/视图 JS/
    各页 API 全 200，服务下发的 cut_ship.js 含 6 处新口径标记）；
  - 真实 Vue3 全量构建 + 仓库真实视图源码 + 活服务 API 的 jsdom DOM 巡页：
    `/tmp/f08_evidence/dom_tour.log` 与 `dom_tour_report.json`
    （27/27 断言通过、零页面错误；含在裁切页真实选中等外卷盘并点击提交、
    错误上屏点名等外且单号不落表的交互），各页渲染快照在
    `/tmp/f08_evidence/dom/01_dashboard.html … 05_yarn_desk.html`。
  - 说明：Playwright/Chromium 官方 CDN 在本容器限速约 20KB/s 未完成下载，
    截图脚本 `/tmp/f08_tour/tour_f08_pages.py` 已备好，浏览器就绪后可补截图；
    DOM 巡页执行的是同一批真实前端源码与同一后端，覆盖题面五页与点击链路。

## 5. 本轮联改清单（两处以上，禁止单点救三红）

| 文件 | 层面 | 改动 |
| --- | --- | --- |
| `backend/rules.py` | 等级政策 | 白名单 `is_shippable_grade`；`assert_proof_grade_ok` fail-closed 认等外；手册文案 |
| `backend/locks_svc.py` | 并发令牌 | 占位键 `等级发运互斥`、`GradeShipContention`、原子令牌收发 |
| `backend/cutship_svc.py` | **写口（甲路径）** | 同事务等级闸+插单、令牌、争用/拒发痕；`reel_readiness` 读模型 |
| `backend/reports_svc.py` | 对账报告 | `grade_ship_reconcile`；总览违规口径 |
| `backend/proof_svc.py` | 检定写态 | 等级→卷盘状态统一口径；desk fail_count 同口径 |
| `backend/domain_ref.py` | 参考解释 | `pass_ship` 复用白名单 |
| `backend/db.py` | 连接 | `busy_timeout` |
| `app.py` | HTTP 入口 | 裁切写端点每请求独立连接 |
| `frontend/js/views/cut_ship.js` | **裁切发运页** | 就绪灯/齐套表/等级对账列/错误上屏 |
| `frontend/js/views/proof_desk.js` | 破断检台页 | `gradeTagClass` 等外红签 |
| `frontend/js/views/dashboard.js` | 总览页 | 等级违规指标与错位告警面板 |
| `frontend/css/app.css` | 样式 | 状态灯/拒发行/告警卡 |
| `pytest.ini` | 测试收集 | 纳入 `ry_f08_*.py` |
| `fixtures/ry_f08_reject_grade.json`、`tests/ry_f08_common.py`、`tests/conftest.py`、`tests/ry_f08_*.py`、`scripts/race_ry_f08_reject.py` | 夹具/红测/并发脚本 | 事故复现与闸 |

> 并发争用段（占位键令牌协议、落败方争用痕、双改禁令）按题面**另起**，
> 正文不在本册展开，见 `docs/ropeyard-08-并发争用备忘.md` 与
> `tests/ry_f08_race_reject.py`、`scripts/race_ry_f08_reject.py`。

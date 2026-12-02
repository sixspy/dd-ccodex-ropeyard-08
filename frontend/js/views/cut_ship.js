/* ropeyard-08 · 裁切发运页：等级闸就绪态驱动发运灯。
 * 等外/不合格卷盘一律红 lamp + 「禁发」，页面绝不把等外标成可发齐套；
 * 已落库的历史错位正式单在对账列亮「等级错位」红签，不亮成功灯。 */
const CUT_SHIP_QUALIFIED_GRADES = ["特级", "一级", "合格"];

const ViewCutShip = {
  emits: ["msg"],
  data() {
    return {
      desk: null,
      reels: [],
      readiness: [],
      form: { order_code: "", reel_id: null, cut_m: 100, dest: "", note: "", mode: "formal" },
    };
  },
  computed: {
    readinessMap() {
      const m = {};
      for (const r of this.readiness) m[r.reel_id] = r;
      return m;
    },
    selectedReady() {
      if (this.form.reel_id == null) return null;
      return this.readinessMap[Number(this.form.reel_id)] || null;
    },
  },
  async mounted() {
    await this.reload();
  },
  methods: {
    async reload() {
      try {
        this.desk = (await RopeApi.cutDesk()).data;
        this.readiness = (this.desk && this.desk.reel_readiness) || [];
        this.reels = (await RopeApi.reels()).items || [];
      } catch (e) {
        this.$emit("msg", e.message);
      }
    },
    gradeClass(grade) {
      return CUT_SHIP_QUALIFIED_GRADES.indexOf(grade) >= 0 ? "ok" : "bad";
    },
    lampClass(r) {
      const tone = r.lamp === "green" ? "green" : r.lamp === "red" ? "red" : "gray";
      return "lamp lamp-" + tone;
    },
    reelOptionLabel(r) {
      const rd = this.readinessMap[r.id];
      let tag = "[无正式检]";
      if (rd && rd.grade) tag = "[" + rd.grade + (rd.shippable ? "·可发" : "·禁发") + "]";
      return r.reel_code + " 余" + r.residual_m + "米 " + tag;
    },
    orderGrade(o) {
      const rd = this.readinessMap[o.reel_id];
      return rd ? rd.grade : "";
    },
    orderMismatch(o) {
      const rd = this.readinessMap[o.reel_id];
      return !!(rd && rd.grade && !rd.shippable);
    },
    async create() {
      try {
        await RopeApi.cutCreate({
          order_code: this.form.order_code,
          reel_id: Number(this.form.reel_id),
          cut_m: Number(this.form.cut_m),
          dest: this.form.dest,
          note: this.form.note,
          mode: this.form.mode,
        });
        this.$emit("msg", this.form.mode === "shadow" ? "影子发运单已提交（升正仍受等级闸）" : "正式发运单已提交");
        await this.reload();
      } catch (e) {
        /* 等外禁发等 400 由后端事务闸返回，原样上屏，禁止前端吞错假绿 */
        this.$emit("msg", e.message);
        await this.reload();
      }
    },
    async promote(id) {
      try {
        await RopeApi.cutPromote(id);
        this.$emit("msg", "影子发运已升正");
        await this.reload();
      } catch (e) {
        this.$emit("msg", e.message);
        await this.reload();
      }
    },
  },
  template: `
  <div>
    <div class="panel">
      <h2>裁切发运</h2>
      <p style="color:#9aadc2">正式发运须绑定特级/一级/合格正式检定并同事务扣余长；破断检判「等外」一律拒发，正式区零新增。影子单升正再过同一等级闸。</p>
      <div class="row">
        <label>单号<input v-model="form.order_code"/></label>
        <label>卷盘
          <select v-model="form.reel_id">
            <option :value="null">选择</option>
            <option v-for="r in reels" :key="r.id" :value="r.id">{{ reelOptionLabel(r) }}</option>
          </select>
        </label>
        <label>裁切米<input type="number" v-model.number="form.cut_m"/></label>
        <label>去向<input v-model="form.dest"/></label>
        <label>模式
          <select v-model="form.mode"><option value="formal">正式</option><option value="shadow">影子</option></select>
        </label>
        <button class="btn" @click="create">提交</button>
      </div>
      <div v-if="selectedReady" class="ready-hint" :class="selectedReady.lamp==='red' ? 'ready-hint-bad' : selectedReady.lamp==='green' ? 'ready-hint-ok' : 'ready-hint-gray'">
        <span :class="lampClass(selectedReady)"></span>
        <span>等级栏：{{ selectedReady.grade || '无等级' }} ｜
          <template v-if="selectedReady.ready_complete">可发齐套</template>
          <template v-else>不可发齐套</template>
          ｜ {{ selectedReady.reason }}</span>
      </div>
    </div>

    <div class="panel" v-if="desk">
      <h2>卷盘等级就绪 · 可发齐套口径</h2>
      <table>
        <thead><tr><th>状态灯</th><th>卷盘</th><th>机次</th><th>破断等级</th><th>正式检定</th><th>余长米</th><th>就绪判定</th></tr></thead>
        <tbody>
          <tr v-for="r in readiness" :key="r.reel_id" :class="{ 'row-reject': r.state==='reject_grade' }">
            <td><span :class="lampClass(r)" :title="r.reason"></span></td>
            <td>{{ r.reel_code }}</td>
            <td>{{ r.run_id }}</td>
            <td><span class="tag" :class="r.grade_ok ? 'ok' : 'bad'">{{ r.grade || '无正式检' }}</span></td>
            <td>{{ r.proof_code || '—' }}</td>
            <td>{{ r.residual_m }}</td>
            <td>
              <span v-if="r.ready_complete" class="tag ok">可发齐套</span>
              <span v-else-if="r.shippable" class="tag ok">等级可发</span>
              <span v-else-if="r.state==='reject_grade'" class="tag bad">等外禁发</span>
              <span v-else class="tag shadow">暂不可发</span>
              <div class="cell-reason">{{ r.reason }}</div>
            </td>
          </tr>
        </tbody>
      </table>
    </div>

    <div class="panel" v-if="desk">
      <h2>正式发运 · 合计 {{ desk.total_cut_m }} 米</h2>
      <table>
        <thead><tr><th>单号</th><th>卷盘</th><th>等级对账</th><th>米</th><th>去向</th></tr></thead>
        <tbody>
          <tr v-for="o in desk.formal" :key="o.id" :class="{ 'row-reject': orderMismatch(o) }">
            <td>{{ o.order_code }}</td>
            <td>{{ o.reel_id }}</td>
            <td>
              <span v-if="orderGrade(o)" class="tag" :class="gradeClass(orderGrade(o))">{{ orderGrade(o) }}</span>
              <span v-else class="tag shadow">无等级</span>
              <span v-if="orderMismatch(o)" class="tag bad" style="margin-left:6px">等级发运错位·等外禁发</span>
            </td>
            <td>{{ o.cut_m }}</td>
            <td>{{ o.dest }}</td>
          </tr>
        </tbody>
      </table>
      <h2 style="margin-top:14px">影子发运</h2>
      <table>
        <thead><tr><th>单号</th><th>卷盘</th><th>米</th><th></th></tr></thead>
        <tbody>
          <tr v-for="o in desk.shadow" :key="o.id">
            <td>{{ o.order_code }}</td><td>{{ o.reel_id }}</td><td>{{ o.cut_m }}</td>
            <td><button class="btn secondary" @click="promote(o.id)">升正</button></td>
          </tr>
        </tbody>
      </table>
    </div>
  </div>`,
};

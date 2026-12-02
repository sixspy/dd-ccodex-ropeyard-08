const ViewDashboard = {
  props: ["msg"],
  emits: ["msg"],
  data() {
    return { data: null };
  },
  async mounted() {
    try {
      const r = await RopeApi.dashboard();
      this.data = r.data;
    } catch (e) {
      this.$emit("msg", e.message);
    }
  },
  template: `
  <div>
    <div class="panel" v-if="data">
      <h2>总览</h2>
      <p style="color:#9aadc2;white-space:pre-wrap">{{ data.blurb }}</p>
      <div class="grid" style="margin-top:12px">
        <div class="stat"><div class="k">纱锭批</div><div class="v">{{ data.lots }}</div></div>
        <div class="stat"><div class="k">已锁定批</div><div class="v">{{ data.locked_lots }}</div></div>
        <div class="stat"><div class="k">运转机次</div><div class="v">{{ data.open_runs }}</div></div>
        <div class="stat"><div class="k">已结批</div><div class="v">{{ data.closed_runs }}</div></div>
        <div class="stat"><div class="k">正式检定</div><div class="v">{{ data.formal_proofs }}</div></div>
        <div class="stat"><div class="k">影子检定</div><div class="v">{{ data.shadow_proofs }}</div></div>
        <div class="stat"><div class="k">正式发运</div><div class="v">{{ data.formal_cuts }}</div></div>
        <div class="stat"><div class="k">卷盘余长米</div><div class="v">{{ data.reel_residual_m }}</div></div>
        <div class="stat" :class="{ 'stat-danger': data.grade_ship_violations > 0 }">
          <div class="k">等外/不合格检定</div>
          <div class="v">{{ data.rejected_grade_proofs }}</div>
        </div>
        <div class="stat" :class="{ 'stat-danger': data.grade_ship_violations > 0 }">
          <div class="k">等级发运错位</div>
          <div class="v">{{ data.grade_ship_violations }}</div>
        </div>
      </div>
      <div class="panel" v-if="data.grade_ship_alerts && data.grade_ship_alerts.length" style="margin-top:12px;border-color:var(--danger)">
        <h2 style="color:#ff9c9c">等级发运错位告警（等外检却正式发运）</h2>
        <table>
          <thead><tr><th>卷盘</th><th>等级</th><th>检定号</th><th>正式发运单</th><th>去向</th><th>判定</th></tr></thead>
          <tbody>
            <tr v-for="(a,i) in data.grade_ship_alerts" :key="i" class="row-reject">
              <td>{{ a.reel_code }} (#{{ a.reel_id }})</td><td><span class="tag bad">{{ a.grade }}</span></td>
              <td>{{ a.proof_code }}</td><td>{{ a.order_code }}</td><td>{{ a.dest }}</td>
              <td>{{ a.detail }}</td>
            </tr>
          </tbody>
        </table>
      </div>
      <p v-else-if="data" class="ok-line">等级对账正常：无等外/不合格卷盘落入正式发运。</p>
    </div>
    <div class="panel" v-if="data">
      <h2>手册要点</h2>
      <table>
        <thead><tr><th>条目</th><th>说明</th></tr></thead>
        <tbody>
          <tr v-for="h in data.handbook" :key="h.title"><td>{{ h.title }}</td><td>{{ h.body }}</td></tr>
        </tbody>
      </table>
    </div>
  </div>`,
};

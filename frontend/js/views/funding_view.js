window.FundingView = {
  props: ["snapshots", "ledgers", "instruments", "batches"],
  emits: ["refresh"],
  data() {
    return { form: { code: "", instrument_id: "", rate: "0.0001", mark_price: "", period_start: "", period_end: "" }, err: "", notice: "" };
  },
  computed: {
    official() {
      return (this.batches || []).find((b) => b.official === 1 && b.status === "official") || null;
    },
  },
  methods: {
    async create() {
      this.err = "";
      try {
        const now = Date.now() / 1000;
        await BasisAPI.createFunding({
          code: this.form.code,
          instrument_id: Number(this.form.instrument_id),
          rate: Number(this.form.rate),
          mark_price: this.form.mark_price === "" ? null : Number(this.form.mark_price),
          period_start: Number(this.form.period_start || now - 28800),
          period_end: Number(this.form.period_end || now),
        });
        this.$emit("refresh");
      } catch (e) { this.err = e.message; }
    },
    async accrue(id) {
      this.err = "";
      try { await BasisAPI.accrueFunding(id); this.$emit("refresh"); }
      catch (e) { this.err = e.message; }
    },
    async voidSnap(id) {
      this.err = ""; this.notice = "";
      try {
        await BasisAPI.voidFunding(id);
        this.$emit("refresh");
      } catch (e) {
        // 官方期整笔拒写：把后端拒写痕（争用核销 / 取舍两段）原样呈现
        this.err = e.message || "作废被拒";
        try {
          const logs = await BasisAPI.audit("void_rejected");
          const hit = (logs || []).find((x) => String(x.entity_id) === String(id));
          if (hit) this.notice = hit.detail;
        } catch (_) {}
      }
    },
  },
  template: `
  <div>
    <div class="panel" v-if="official">
      <h3>官方结算在册</h3>
      <p class="meta">
        {{ official.code }}（官方期）覆盖中：已计提费率禁止作废，正式费率状态保持 accrued；
        作废企图整笔拒写并留争用痕。结算封批升正与费率作废共用「官方期费率作废互斥」。
      </p>
    </div>
    <div class="panel">
      <h3>新建资金费率快照</h3>
      <div class="form-grid">
        <div><label>编码</label><input v-model="form.code" /></div>
        <div><label>标的</label>
          <select v-model="form.instrument_id"><option value="">选择</option>
            <option v-for="i in instruments" :value="i.id">{{ i.symbol }}</option></select></div>
        <div><label>费率</label><input v-model="form.rate" /></div>
        <div><label>标记价(可空)</label><input v-model="form.mark_price" /></div>
      </div>
      <div class="row"><button class="btn" @click="create">创建草稿快照</button></div>
      <div class="err" v-if="err">{{ err }}</div>
    </div>
    <div class="panel">
      <h3>费率快照</h3>
      <table>
        <thead><tr><th>编码</th><th>标的</th><th>费率</th><th>标记价</th><th>状态</th><th>操作</th></tr></thead>
        <tbody>
          <tr v-for="r in snapshots" :key="r.id">
            <td>{{ r.code }}</td><td>{{ r.instrument_id }}</td><td>{{ r.rate }}</td><td>{{ r.mark_price }}</td>
            <td>{{ r.status }}</td>
            <td>
              <button class="btn secondary" v-if="r.status==='draft'" @click="accrue(r.id)">正式计提</button>
              <button class="btn danger" v-if="r.status!=='settled' && r.status!=='void'"
                      :disabled="!!official && (r.status==='accrued')"
                      :title="!!official && r.status==='accrued' ? '官方结算在册，作废整笔拒写' : ''"
                      @click="voidSnap(r.id)">作废</button>
            </td>
          </tr>
        </tbody>
      </table>
      <div class="err" v-if="notice" style="white-space:pre-line">{{ notice }}</div>
    </div>
    <div class="panel">
      <h3>费率台账</h3>
      <table>
        <thead><tr><th>编码</th><th>快照</th><th>簿</th><th>仓位</th><th>支付</th><th>状态</th></tr></thead>
        <tbody>
          <tr v-for="r in ledgers" :key="r.id">
            <td>{{ r.code }}</td><td>{{ r.snapshot_id }}</td><td>{{ r.sleeve_id }}</td>
            <td>{{ r.position_qty }}</td><td>{{ r.payment }}</td><td>{{ r.status }}</td>
          </tr>
        </tbody>
      </table>
    </div>
  </div>`
};

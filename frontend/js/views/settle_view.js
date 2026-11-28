window.SettleView = {
  props: ["batches", "ledgers"],
  emits: ["refresh"],
  data() { return { title: "日终结算", err: "", notice: "" }; },
  computed: {
    official() {
      return (this.batches || []).find((b) => b.official === 1 && b.status === "official") || null;
    },
    accruedRows() {
      return (this.ledgers || []).filter((l) => l.status === "accrued");
    },
  },
  methods: {
    async create() {
      this.err = ""; this.notice = "";
      try { await BasisAPI.createBatch({ title: this.title }); this.$emit("refresh"); }
      catch (e) { this.err = e.message; }
    },
    async lock(id) {
      this.err = ""; this.notice = "";
      try { await BasisAPI.lockBatch(id); this.$emit("refresh"); }
      catch (e) { this.err = e.message; }
    },
    async promote(id) {
      this.err = ""; this.notice = "";
      try { await BasisAPI.promoteBatch(id); this.$emit("refresh"); }
      catch (e) {
        // 升正拒写：费率态与官方期同核失败时，落骤的争用核销 / 取舍两段原样呈现
        this.err = e.message || "升正被拒";
      }
    }
  },
  template: `
  <div>
    <div class="panel">
      <h3>新建结算批次</h3>
      <div class="row">
        <input v-model="title" style="max-width:280px" />
        <button class="btn" @click="create">生成草稿</button>
      </div>
      <div class="err" v-if="err">{{ err }}</div>
    </div>
    <div class="panel">
      <h3>结算封批 · 官方期与费率态同核</h3>
      <p class="meta">
        官方期：<b>{{ official ? official.code : '未在册' }}</b>；
        在册 accrued 费率行：<b>{{ accruedRows.length }}</b> 行。
        升正即在锁内双写 official 与费率 settled，并逐行核销结算条目；两路抢
        「官方期费率作废互斥」单胜，败方零正式改。
      </p>
      <table v-if="accruedRows.length">
        <thead><tr><th>费率行</th><th>簿</th><th>标的</th><th>支付</th><th>状态</th></tr></thead>
        <tbody>
          <tr v-for="l in accruedRows" :key="l.id">
            <td>{{ l.code }}</td><td>{{ l.sleeve_id }}</td><td>{{ l.instrument_id }}</td>
            <td>{{ l.payment }}</td><td>{{ l.status }}</td>
          </tr>
        </tbody>
      </table>
    </div>
    <div class="panel">
      <h3>结算批次</h3>
      <table>
        <thead><tr><th>编码</th><th>标题</th><th>状态</th><th>官方</th><th>费率条数</th><th>MTM合计</th><th>操作</th></tr></thead>
        <tbody>
          <tr v-for="r in batches" :key="r.id">
            <td>{{ r.code }}</td><td>{{ r.title }}</td><td>{{ r.status }}</td>
            <td>{{ r.official }}</td><td>{{ r.funding_count }}</td><td>{{ r.mtm_total }}</td>
            <td>
              <button class="btn secondary" v-if="r.status==='draft'" @click="lock(r.id)">锁定</button>
              <button class="btn" v-if="r.status==='locked'" @click="promote(r.id)">升正</button>
            </td>
          </tr>
        </tbody>
      </table>
    </div>
  </div>`
};

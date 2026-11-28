window.MarksView = {
  props: ["rows", "mtm", "instruments", "batches"],
  emits: ["refresh"],
  data() {
    return { form: { instrument_id: "", mark: "", index_price: "" }, err: "" };
  },
  computed: {
    official() {
      return (this.batches || []).find((b) => b.official === 1 && b.status === "official") || null;
    },
    locked() {
      return (this.batches || []).find((b) => b.status === "locked") || null;
    },
  },
  methods: {
    async save() {
      this.err = "";
      try {
        await BasisAPI.upsertMark({
          instrument_id: Number(this.form.instrument_id),
          mark: Number(this.form.mark),
          index_price: Number(this.form.index_price),
        });
        this.$emit("refresh");
      } catch (e) { this.err = e.message; }
    }
  },
  template: `
  <div>
    <div class="panel" v-if="official || locked">
      <h3>盯市快照门禁</h3>
      <p class="meta">
        <span v-if="locked">锁定批次 {{ locked.code }} 在册：标记价写入被拒（封批窗口，后端强制）。</span>
        <span v-if="official">官方期 {{ official.code }} 在册：盯市以官方批次快照为口径。</span>
        官方期费率作废互斥属资金费率/结算封批两页，不在本页改写。
      </p>
    </div>
    <div class="panel">
      <h3>更新标记价</h3>
      <div class="form-grid">
        <div><label>标的</label>
          <select v-model="form.instrument_id"><option value="">选择</option>
            <option v-for="i in instruments" :value="i.id">{{ i.symbol }}</option></select></div>
        <div><label>标记价</label><input v-model="form.mark" /></div>
        <div><label>指数价</label><input v-model="form.index_price" /></div>
      </div>
      <div class="row"><button class="btn" @click="save">写入</button></div>
      <div class="err" v-if="err">{{ err }}</div>
    </div>
    <div class="panel">
      <h3>标记价</h3>
      <table>
        <thead><tr><th>标的</th><th>标记</th><th>指数</th><th>基差(bps)</th><th>状态</th></tr></thead>
        <tbody>
          <tr v-for="r in rows" :key="r.instrument_id">
            <td>{{ r.symbol || r.instrument_id }}</td><td>{{ r.mark }}</td><td>{{ r.index_price }}</td>
            <td>{{ r.basis_bps }}</td><td>{{ r.status }}</td>
          </tr>
        </tbody>
      </table>
    </div>
    <div class="panel">
      <h3>盯市未实现</h3>
      <table>
        <thead><tr><th>簿</th><th>标的</th><th>仓位</th><th>均价</th><th>标记</th><th>UPNL</th></tr></thead>
        <tbody>
          <tr v-for="(r,i) in mtm" :key="i">
            <td>{{ r.sleeve_id }}</td><td>{{ r.instrument_id }}</td><td>{{ r.qty }}</td>
            <td>{{ r.avg_entry }}</td><td>{{ r.mark }}</td><td>{{ r.upnl }}</td>
          </tr>
        </tbody>
      </table>
    </div>
  </div>`
};

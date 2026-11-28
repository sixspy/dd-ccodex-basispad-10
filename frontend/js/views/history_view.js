window.HistoryView = {
  props: ["events"],
  template: `
  <div class="panel">
    <h3>业务时间线</h3>
    <p class="meta">含官方期作废/升正拒写痕（kind=reject），争用核销与取舍可在审计页下钻。</p>
    <table>
      <thead><tr><th>类型</th><th>编码</th><th>状态</th><th>时间</th></tr></thead>
      <tbody>
        <tr v-for="(r,i) in events" :key="i" :class="{reject: r.kind==='reject'}">
          <td>{{ r.kind }}</td><td>{{ r.code }}</td><td>{{ r.status }}</td>
          <td>{{ r.created_at }}</td>
        </tr>
      </tbody>
    </table>
  </div>`
};

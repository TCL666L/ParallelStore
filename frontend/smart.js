
"use strict";

const smartUI = (() => {
  const h = escapeHTML;
  const fmt = x => x == null ? "—" : Number(x).toLocaleString("zh-CN",{maximumFractionDigits:2});
  const cash = x => x == null ? "—" : "¥" + fmt(x);
  const pct = x => x == null ? "—" : fmt(x * 100) + "%";
  const diff = x => x == null ? "—" : (x > 0 ? "+" : x < 0 ? "−" : "") + cash(Math.abs(x));
  const decisions = {trial:"建议小范围试点",hold:"暂缓执行",review:"待人工复核",insufficient:"证据不足"};
  const bands = {P25:"保守情景 · P25",P50:"基准情景 · P50",P75:"乐观情景 · P75"};
  const goals = {profit:"提高毛利润",inventory:"消化库存",revenue:"提高销售额",traffic:"增加客流"};
  const calendar = {workday:"工作日",weekend:"周末",holiday:"节假日"};
  const weather = {live:"实时查询",cache:"近期缓存",fallback_cache:"接口失败 · 使用缓存",historical:"历史回放",unavailable:"天气获取失败"};
  const condition = {pass:"满足",fail:"不满足",unknown:"无法核实"};
  const components = {product:"商品和生命周期",audience:"客群和消费能力",location:"商圈和门店",environment:"天气和日历",business:"库存、价格带和目标"};
  let controller, revision = 0;

  function dispose() {
    controller?.abort();
    controller = null;
    revision += 1;
  }

  function panel() {
    return `<section id="smart-panel" class="surface">
      <div class="surface-head"><div><h2>智能经营推演</h2><p>选择一条已确认的门店经验，用目标店环境和历史对照评估迁移。</p></div></div>
      <div class="smart-inputs">
        <label>目标门店<select id="profile-store">${options(state.region.stores.map(s => [s.id,s.name]),enterpriseUI.target())}</select></label>
        <label>经营环境<select id="smart-mode"><option value="live">实时天气</option><option value="replay">历史回放</option></select></label>
        <label>推演日期<input type="date" id="smart-day" disabled></label>
        <label class="smart-select">营销经验<select id="smart-strategy" disabled><option value="">正在读取经验…</option></select></label>
        <button type="button" id="smart-run" class="button" disabled>一键智能推演</button>
      </div>
      <details id="smart-filters"><summary>筛选经验</summary>
        <div class="smart-filters">
          <label>来源地区<select id="smart-region"></select></label>
          <label>来源门店<select id="smart-source"></select></label>
          <label>品类<select id="smart-category"></select></label>
          <label>经营目标<select id="smart-goal"></select></label>
          <label>商品关键词<input type="search" id="smart-product" maxlength="60"></label>
        </div>
      </details>
      <p id="smart-description" class="help" role="status"></p>
      <div id="smart-result" aria-live="polite"></div>
      ${manager() ? "" : '<details id="smart-history"><summary>智能推演历史</summary><div id="smart-history-list"></div><div id="smart-history-result"></div></details>'}
    </section>`;
  }

  const item = (label,value) => `<div><dt>${h(label)}</dt><dd>${h(value)}</dd></div>`;

  function cards(projection) {
    const {baseline,scenarios,breakeven} = projection;
    const all = [{label:"不执行 · 原价",metrics:baseline},...scenarios.map(s => ({...s,label:bands[s.label]}))];
    return `<div class="smart-scenarios">${all.map(({label,metrics,changes,contribution,historical_rate}) => `<article class="smart-scenario">
      <h4>${h(label)}</h4><strong>${cash(metrics.gross_profit)}</strong><small>商品毛利润 ${changes ? h(diff(changes.gross_profit)) : ""}</small>
      <dl>${item("单价",cash(metrics.price))}${item("预计销量",fmt(metrics.sales)+" 件")}
      ${item("销售额",cash(metrics.revenue)+(changes ? "（"+diff(changes.revenue)+"）" : ""))}
      ${item("剩余库存",fmt(metrics.remaining)+" 件")}
      ${changes ? item("历史参考变化率",pct(historical_rate))+item("扣除营销成本后增量",cash(contribution)) : ""}</dl>
      </article>`).join("")}</div>
      <p class="help">毛利润持平${breakeven.units == null ? "不可达" : "需销售 "+fmt(breakeven.units)+" 件（"+fmt(breakeven.uplift)+"%）"}。${breakeven.state==="insufficient_stock" ? " 参考库存不足以达到持平销量。" : ""}
      ${projection.negative_unit_margin ? " 该售价低于单位商品成本。" : ""}
      ${projection.daily_extra_cost == null ? " 单日额外成本未知，无法计算扣除成本后的增量贡献。" : " 单日额外成本 "+cash(projection.daily_extra_cost)+"。"}
      ${h(projection.stock_context)}。</p>`;
  }

  function audit(data) {
    const cases = data.cases.map(c => `<details><summary>${h(c.activity)} · ${h(c.treatment_store)} / ${h(c.control_store)} · ${pct(c.rate)}</summary>
      <p>${h(c.start)} 至 ${h(c.end)} · ${h(c.sku)} · 对照 ${h(c.control)} · 相似度 ${pct(c.similarity)}</p>
      <p>执行组日均 ${fmt(c.T0)} → ${fmt(c.T1)} 件，对照组日均 ${fmt(c.C0)} → ${fmt(c.C1)} 件。</p>
      <p>前置窗口 ${h(c.pre_dates.join("、"))}</p>
      <p>执行组原始净销量 ${h(c.treated_pre.join("、"))} → ${h(c.treated_during.join("、"))}；对照组 ${h(c.control_pre.join("、"))} → ${h(c.control_during.join("、"))}</p>
      <p>${h(c.reason)}</p></details>`).join("");
    return `<details class="smart-detail"><summary>工具调用和历史样本依据</summary>
      <p>${h(data.agent_mode)} · ${h(data.rule_version)}</p>
      <ul class="smart-traces">${data.tools.map(t => `<li><strong>${h(t.tool)}</strong> ${h(t.purpose)} · ${h(t.source)} · ${h(weather[t.status] || t.status)} · ${fmt(t.ms)} ms
        <small>${h(Object.entries(t.summary).filter(([,v]) => v != null).map(([k,v]) => k+" "+v).join(" · "))}</small></li>`).join("")}</ul>
      ${data.baseline ? `<p>基线 ${h(data.baseline.method)}。使用 ${data.baseline.dates.length} 日，截止 ${h(data.cutoff)}。</p>
      <p>${h(data.baseline.dates.join("、"))}</p>` : ""}
      <p>参考增量率 = 执行组期间日均销量 ÷ 执行组前期日均销量 − 对照组期间日均销量 ÷ 对照组前期日均销量。按相似度加权取经验分位数。</p>
      <p>入选 ${data.cases.length} 组 · 排除 ${data.excluded.length} 组</p>${cases}
      ${data.excluded.length ? `<details><summary>样本排除原因</summary><ul>${data.excluded.map(c => `<li>${h(c.activity)} · ${h(c.reason)}</li>`).join("")}</ul></details>` : ""}
      </details>`;
  }

  function showAdvice(node, advice) {
    node.innerHTML = advice ? `<h4>${h(advice.label)}</h4><p>${h(advice.source)}</p>
      ${advice.local_explanation ? advice.local_explanation.map(section => `<p>${h(section.text)}</p>`).join("") :
        `<ul>${advice.suggestions.map(line => `<li>${h(line)}</li>`).join("")}</ul>`}
      ${advice.activity_ids.length ? `<p>参考活动 ${h(advice.activity_ids.join("、"))}</p>` : ""}` : "";
  }

  function resultMarkup(data, readonly = false) {
    const e = data.environment, s = data.strategy, d = data.store, recent = data.recent["30"], inventory = data.inventory;
    return `<div class="smart-result">
      ${readonly ? `<p class="help">${h(data.id)} · ${h(data.day)} · ${h(data.saved_at)} 保存的快照</p>` : ""}
      <section><div class="surface-head"><div><h3>目标门店经营环境</h3><p>${h(d.name)} · ${h(d.city)} · ${h(d.district)} · ${h(d.audience)}</p></div>
      <span class="pill ${e.status==="unavailable" ? "" : "good"}">${h(weather[e.status])}</span></div>
      <dl class="smart-strip">
        ${item("当地日期",data.day+" · 周"+"一二三四五六日"[e.weekday-1]+" · "+(calendar[e.day_type] || "日历待核"))}
        ${item("降水与气温",e.status==="unavailable" ? e.error || "暂无可用天气数据" :
          (e.description || e.weather || "未知")+" · "+fmt(e.temperature)+"°C"+(e.rain_mm == null ? "" : " · "+fmt(e.rain_mm)+" mm"))}
        ${item("当日高低温／降水概率",fmt(e.max_temperature)+" / "+fmt(e.min_temperature)+"°C · "+fmt(e.rain_probability)+(e.rain_probability == null ? "" : "%"))}
        ${item("最近库存 · 合成",inventory && inventory.units != null ? inventory.units+" 件 · "+inventory.day : "无可用记录")}
        ${item("近 30 天日均销售额 · 合成",cash(recent.daily_revenue_cents == null ? null : recent.daily_revenue_cents/100)+" · "+recent.days+" 日")}
        ${item("天气来源",e.source+(e.weather_time ? " · "+e.weather_time : ""))}
      </dl><p class="help">经营数据截止 ${h(data.cutoff)}。天气${e.fetched_at ? "获取于 "+h(e.fetched_at) : "来源见上"}。推演以最近合成期末库存为代理。</p></section>
      <section><div class="surface-head"><div><h3>经验适配分析</h3><p>${h(s.region_name)} · ${h(s.store_name)} · ${h(s.manager_name)} · ${h(s.id)} V${h(s.version)}</p></div>
        <span class="pill">${h(decisions[data.decision])}</span></div>
        <p>${h(s.action)} · ${h(s.mapping)} · ${h(s.data_source)}</p>
        <div class="smart-fit"><span>适配分 <strong>${fmt(data.fit?.score)}</strong></span><span>覆盖率 <strong>${pct(data.fit?.coverage)}</strong></span>
          <span>历史证据 <strong>${h(data.estimate.level)}</strong> · ${data.estimate.count} 组</span></div>
        <p class="help">初始业务权重用于适配比较，未经真实经营数据校准。${h(data.estimate.reasons.join("。"))}。</p>
        <ul class="smart-checks">${data.conditions.map(c => `<li><strong data-check="${c.state}">${condition[c.state]}</strong> ${h(c.condition)} <small>${h(c.reason)}</small></li>`).join("")}</ul>
        ${data.fit ? `<details><summary>查看评分方法</summary><ul>${data.fit.components.map(c => `<li>${h(components[c.key])} · ${c.weight}% 权重 · ${fmt(c.score)} 分 · ${h(c.basis)}</li>`).join("")}</ul></details>` : ""}
      </section>
      <section><h3>单日经营情景</h3><p class="help">历史相似对照的经验分布，经营数据为合成样例。商品毛利润仅计商品成本。</p>
      ${data.projection ? cards(data.projection) : `<p class="empty">${h((data.blocks || ["需确认商品目录映射"]).join("；"))}</p>`}
      </section>
      <section><div class="surface-head"><div><h3>经营建议</h3></div>
        ${readonly ? "" : `<div class="smart-actions"><button type="button" class="button secondary" id="smart-analyze">生成 AI 建议</button>
          ${manager() ? "" : '<button type="button" class="button secondary" id="smart-save">保存智能推演</button>'}${pilotUI.entry(data)}</div>`}
        ${readonly ? pilotUI.entry(data) : ""}</div>
        ${data.facts.map(x => `<p>${h(x)}</p>`).join("")}
        <h4>经营建议依据 · ${h(decisions[data.decision])}</h4>
        <ul class="smart-decision">${(data.decision_reasons || []).map(reason => `<li>${h(reason.text)}</li>`).join("")}</ul>
        ${data.recorded_decision && data.recorded_decision!==data.decision ?
          `<p class="help">历史建议为「${h(decisions[data.recorded_decision])}」。当前依据原快照数字复核经营建议。</p>` : ""}
        <div class="smart-advice"></div><p class="smart-action-status help" role="status"></p>
      </section>${audit(data)}
    </div>`;
  }

  function bind() {
    dispose();
    const root = $("smart-panel");
    if (!root) return;
    const target = enterpriseUI.target();
    const user = scope();
    const current = () => root.isConnected && page()==="simulation" && enterpriseUI.target()===target;
    const selector = $("smart-strategy"), day = $("smart-day"), mode = $("smart-mode"), run = $("smart-run");
    const out = $("smart-result"), explain = $("smart-description");
    const history = $("smart-history");
    const filters = ["region","source","category","goal","product"].map(key => $("smart-"+key));
    let available = [], bounds, result, listRevision = 0;
    const context = () => ({scope:user,target_store:target});
    const settings = () => ({...context(),mode:mode.value,day:day.value || null});
    const resultActive = token => current() && token===revision;

    function reset() {
      dispose();
      result = null;
      out.innerHTML = "";
      run.disabled = !selector.value;
    }
    function choices(clear) {
      const [region,source,category,goal,product] = filters.map(field => field.value);
      const q = product.trim().toLowerCase();
      const items = available.filter(s => (!region || s.region_id===region) && (!source || s.store_id===source)
        && (!category || s.category===category) && (!goal || s.context.goal===goal)
        && (!q || (s.title+" "+s.product+" "+s.sku).toLowerCase().includes(q)));
      const value = clear ? "" : selector.value;
      selector.innerHTML = options([["",items.length ? "选择营销经验" : "没有符合条件的经验"],...items.map(s =>
        [s.id+"@"+s.version,s.title+" · "+s.store_name+" · V"+s.version])],value);
      selector.disabled = !items.length;
      describe();
    }
    function describe() {
      reset();
      const selected = available.find(s => s.id+"@"+s.version===selector.value);
      explain.textContent = selected ? [selected.region_name, selected.store_name, selected.manager_name, selected.action,
        selected.trigger, selected.scenario, selected.limitations, selected.context.required_conditions,
        selected.context.exclusions,pilotUI.reliability(selected.reliability,true)].filter(Boolean).join(" · ") : "先选择一条经验。历史回放使用合成天气和当日前的经营记录。";
    }
    async function refresh() {
      const seq = ++listRevision;
      reset();
      selector.disabled = run.disabled = true;
      for (const filter of filters) filter.disabled = true;
      selector.innerHTML = '<option value="">正在读取经验…</option>';
      explain.textContent = "";
      try {
        const data = await api("/smart/options",settings(),(controller = new AbortController()).signal);
        if (!current() || seq!==listRevision) return;
        bounds = data.bounds;
        day.value = data.day;
        day.min = data.bounds.first_day;
        day.max = data.bounds.last_day;
        available = data.strategies;
        const entries = [
          available.map(s => [s.region_id,s.region_name]),available.map(s => [s.store_id,s.store_name]),
          available.filter(s => s.category).map(s => [s.category,s.product || s.category]),Object.entries(goals),
        ];
        entries.forEach((e,i) => { filters[i].innerHTML = options([["","全部"],...new Map(e)],""); });
        choices(true);
      } catch (error) {
        if (!current() || seq!==listRevision || error.name==="AbortError") return;
        explain.textContent = error.message;
        selector.innerHTML = '<option value="">暂时无法读取经验</option>';
      } finally {
        if (current() && seq===listRevision) for (const filter of filters) filter.disabled = false;
      }
    }
    mode.onchange = () => {
      day.disabled = mode.value==="live";
      day.value = mode.value==="replay" ? bounds?.last_day || "" : "";
      void refresh();
    };
    day.onchange = () => void refresh();
    selector.onchange = describe;
    for (const filter of filters) filter.onchange = () => choices(true);
    filters[4].oninput = () => choices(true);

    async function loadHistory() {
      if (!history?.open || !current()) return;
      const list = $("smart-history-list");
      try {
        const rows = await api("/smart/history",context());
        if (!current() || !history.open) return;
        list.innerHTML = rows.length ? rows.map(r => `<button class="button secondary" type="button" data-smart-history="${h(r.id)}">${h(r.day)} · ${h(r.title)} V${h(r.version)}</button>`).join("") :
          '<p class="help">目标门店暂无已保存的智能推演。</p>';
        list.onclick = async event => {
          const id = event.target.dataset.smartHistory;
          if (!id) return;
          const detail = $("smart-history-result");
          detail.dataset.request = id;
          try {
            const data = await api("/smart/history",{...context(),run_id:id});
            if (!current() || detail.dataset.request!==id) return;
            detail.innerHTML = resultMarkup(data,true);
            showAdvice(detail.querySelector(".smart-advice"),data.analysis);
            pilotUI.bindEntry(detail);
          } catch (error) { if (current() && detail.dataset.request===id) detail.textContent = error.message; }
        };
      } catch (error) { if (current()) list.textContent = error.message; }
    }
    if (history) history.ontoggle = loadHistory;

    function bindActions() {
      const action = name => async () => {
        const token = revision, item = result, buttons = out.querySelectorAll(".smart-actions button");
        const status = out.querySelector(".smart-action-status");
        for (const b of buttons) b.disabled = true;
        status.textContent = name==="analyze" ? "正在生成并核验建议…" : "正在保存固定快照…";
        controller = new AbortController();
        try {
          const data = await api("/smart/"+item.id+"/"+name,context(),controller.signal);
          if (!resultActive(token)) return;
          if (name==="analyze") {
            showAdvice(out.querySelector(".smart-advice"),data);
            status.textContent = "建议已完成来源核验。";
            for (const b of buttons) b.disabled = b.hasAttribute("data-pilot-run") && !item.saved_at;
          } else {
            result = data;
            const registration = out.querySelector("[data-pilot-run]");
            if (registration) { registration.disabled=false; registration.removeAttribute("title"); }
            status.textContent = "已保存智能推演 "+data.id+"。";
            void loadHistory();
          }
        } catch (error) {
          if (!resultActive(token)) return;
          status.textContent = error.message;
          for (const b of buttons) b.disabled = b.hasAttribute("data-pilot-run") && !item.saved_at;
        }
      };
      $("smart-analyze").onclick = action("analyze");
      if ($("smart-save")) $("smart-save").onclick = action("save");
    }

    run.onclick = async () => {
      reset();
      const token = revision;
      const [strategy_id,version] = selector.value.split("@");
      run.disabled = true;
      out.innerHTML = '<p class="help">正在查询经营环境并筛选历史对照…</p>';
      controller = new AbortController();
      try {
        const data = await api("/smart/run",{...settings(),strategy_id,version:Number(version)},controller.signal);
        if (!resultActive(token)) return;
        result = data;
        out.innerHTML = resultMarkup(data);
        bindActions();
        pilotUI.bindEntry(out);
      } catch (error) { if (resultActive(token)) out.textContent = error.message; }
      finally { if (resultActive(token)) run.disabled = false; }
    };
    void refresh();
  }

  return {panel,bind,dispose};
})();


"use strict";

const enterpriseUI = (() => {
  const h = escapeHTML;
  const periodOptions = [7, 30, 90, 365];
  let selectedStore, headerStore, period = 30, profileRequest = 0;
  const labels = {
    product_id: "标准商品", category_id: "标准品类", goal: "经营目标", weather: "适用天气",
    weather_requirement: "天气条件性质", min_temperature: "最低适用温度", max_temperature: "最高适用温度",
    season: "适用季节", day_type: "适用日期类型", district: "适用商圈", audience: "适用客群",
    inventory_condition: "库存条件", executed_from: "实际执行开始", executed_to: "实际执行结束",
    combined_marketing: "组合营销", extra_cost: "额外实施成本（元）",
    exclusions: "明确排除条件", required_conditions: "必须满足的条件", preferences: "一般偏好",
  };
  const days = {workday: "工作日", weekend: "周末", holiday: "节假日"};
  const goals = {profit: "提高毛利润", inventory: "消化库存", revenue: "提高销售额", traffic: "增加客流"};
  const sets = {goal: goals, weather: {sunny: "晴天", cloudy: "多云", rain: "雨天", snow: "雪天"},
    weather_requirement: {required: "必须满足", preference: "一般偏好"},
    season: {spring: "春季", summer: "夏季", autumn: "秋季", winter: "冬季"}, day_type: days,
    combined_marketing: {true: "存在同期营销", false: "单独执行"}};
  const numbers = {min_temperature: [-80, 65, .1], max_temperature: [-80, 65, .1], extra_cost: [0, 10000000, .01]};
  const num = value => value == null ? "—" : Number(value).toLocaleString("zh-CN", {maximumFractionDigits: 2});
  const money = cents => cents == null ? "—" : "¥" + num(cents / 100);
  const percent = ratio => ratio == null ? "—" : num(ratio * 100) + "%";

  function target() {
    const activeStore = $("store").value;
    if (headerStore !== activeStore) {
      headerStore = activeStore;
      selectedStore = activeStore;
    }
    return selectedStore;
  }

  function panel() {
    return `<section class="surface enterprise-profile" aria-labelledby="profile-title">
      <div class="surface-head"><div><h2 id="profile-title">门店经营画像</h2>
        <p>合成经营数据 · 历史表现用于描述性对比</p></div>
        <div class="profile-controls">
          <label>时间范围<select id="profile-period">${options(periodOptions.map(day => [String(day), "近 " + day + " 天"]), String(period))}</select></label>
        </div>
      </div><div id="profile-output" aria-live="polite"><p class="help">正在读取门店数据…</p></div>
    </section>`;
  }

  function bindProfile(onStore) {
    $("profile-store").onchange = event => {
      selectedStore = event.target.value;
      onStore();
    };
    $("profile-period").onchange = event => {
      period = Number(event.target.value);
      void fetchProfile();
    };
    void fetchProfile();
  }

  async function fetchProfile() {
    const output = $("profile-output");
    const serial = ++profileRequest, store = target(), region = regionPath();
    delete output.dataset.store;
    delete output.dataset.days;
    output.innerHTML = '<p class="help">正在读取门店数据…</p>';
    try {
      const profile = await api(region + "/stores/" + encodeURIComponent(store) + "/profile?days=" + period);
      if (serial !== profileRequest || !output.isConnected || target() !== store) return;
      output.dataset.store = profile.store.store_id;
      output.dataset.days = profile.metrics.days;
      output.innerHTML = profileHTML(profile);
    } catch (error) {
      if (serial === profileRequest && output.isConnected) output.innerHTML = '<p class="banner error">' + h(error.message) + "</p>";
    }
  }

  function trend(values, key, label, moneyValue) {
    const width = 470, height = 124, pad = 8;
    const peak = Math.max(0, ...values.map(value => value[key]));
    const maximum = Math.max(1, peak);
    const points = values.map((row, i) => {
      const x = pad + i * (width - 2 * pad) / Math.max(1, values.length - 1);
      const y = height - pad - (height - 2 * pad) * row[key] / maximum;
      return [x.toFixed(1), y.toFixed(1)];
    });
    return `<figure class="profile-chart"><figcaption>${label}</figcaption>
      <svg viewBox="0 0 ${width} ${height}" role="img" aria-label="${label}">
        <path d="M8 ${height - 8}H${width - 8}" stroke="#d3dfda" fill="none"/>
        <polyline points="${points.map(point => point.join(",")).join(" ")}" fill="none" stroke="#197457" stroke-width="2.7"/>
        ${points.length === 1 ? `<circle cx="${points[0][0]}" cy="${points[0][1]}" r="4" fill="#197457"/>` : ""}
      </svg><p class="chart-scale"><span>${h(values[0]?.day)}</span><span>单日峰值 ${moneyValue ? money(peak) : num(peak)}</span><span>${h(values.at(-1)?.day)}</span></p></figure>`;
  }

  function bars(rows, name, value, note, title) {
    const max = Math.max(1, ...rows.map(value));
    return `<figure class="profile-chart"><figcaption>${title}</figcaption><div class="profile-bars">
      ${rows.map(row => `<div><span>${h(name(row))}</span>
        <svg viewBox="0 0 100 8" preserveAspectRatio="none" aria-hidden="true">
        <rect width="100" height="8" rx="2" fill="#e7efeb"/>
        <rect width="${(100 * value(row) / max).toFixed(2)}" height="8" rx="2" fill="#297854"/></svg>
        <small>${h(note(row))}</small></div>`).join("")}</div></figure>`;
  }

  function profileHTML(data) {
    const {store, metrics: m} = data;
    if (!m.days) return '<p class="empty">该截止日没有历史记录。</p>';
    const metrics = [
      ["日均客流", num(m.daily_footfall) + " 人"], ["平均转化率", percent(m.conversion)],
      ["平均客单价", money(m.basket_cents)], ["日均销售额", money(m.daily_revenue_cents)],
      ["日均商品毛利润", money(m.daily_profit_cents)], ["商品毛利率", percent(m.margin)],
    ];
    const executed = data.marketing.filter(item => item.implemented);
    const controls = data.marketing.filter(item => !item.implemented);
    return `<div class="profile-summary">
      <h3>${h(store.name)} <small>${h(store.city)} · ${h(store.district)} · ${num(store.area_sqm)} ㎡</small></h3>
      <p class="meta">${h(store.location)} · ${h(store.audience)} · 偏好 ${h(store.preferences)} · ¥${store.price_low}–${store.price_high}</p>
      <p class="meta">年龄分布 ${Object.entries(store.age_distribution).map(([key, value]) => key + " 岁 " + value + "%").join(" / ")}</p>
      <p class="help" id="profile-window">${data.start} 至 ${data.end} · ${m.days} 个门店日 · 合成经营数据</p>
    </div>
    <dl class="profile-kpis">${metrics.map(([key, value]) => `<div><dt>${key}</dt><dd>${value}</dd></div>`).join("")}</dl>
    <div class="profile-grid">
      ${trend(data.trend, "revenue_cents", "销售额趋势", true)}
      ${trend(data.trend, "footfall", "客流趋势", false)}
      ${bars(data.products, row => row.category_name, row => row.revenue_cents,
        row => money(row.revenue_cents) + " · 库存 " + num(row.closing) + " 件 · 缺货 " + row.stockout_days + " 天", "品类销售分布")}
      ${bars(data.by_weather, row => row.label, row => row.daily_revenue_cents,
        row => money(row.daily_revenue_cents) + "/日 · " + num(row.daily_footfall) + " 人/日 · " + row.days + " 天", "天气与经营表现")}
    </div>
    <p class="help"><strong>日期对比</strong> · ${data.by_day_type.map(row => h(days[row.label]) + " " + row.days + " 天，日均 " + money(row.daily_revenue_cents) + " / " + num(row.daily_footfall) + " 人").join("；")}</p>
    <details><summary>历史营销 · 执行 ${executed.length} 次 · 未执行对照 ${controls.length} 条</summary>
      <p class="help">按商品展示观察期表现，差异不能证明因果效果。组合活动已单独标记。</p>
      <div class="profile-campaigns">${data.marketing.map(row => `<p><strong>${h(row.title)}</strong> · ${row.implemented ? "已执行" : "未执行"}${row.concurrent ? " · 同期营销" : ""}
        · ${h(row.starts_on)} 至 ${h(row.ends_on)} · ${row.observed_days} 个商品日 · 销售 ${money(row.revenue_cents)} · 毛利 ${money(row.profit_cents)}
        · ${row.has_control ? "有可比记录" : "证据不足"}</p>`).join("") || '<p class="help">本期无营销记录。</p>'}</div>
    </details>`;
  }

  function getChoices(key) {
    if (key === "product_id") return (state.products || []).map(row => [row.id, row.name]);
    if (key === "category_id") return (state.products || []).map(row => [row.category, row.category_name]);
    return sets[key] ? Object.entries(sets[key]) : null;
  }

  function valueLabel(key, value) {
    return getChoices(key)?.find(([id]) => id === String(value))?.[1] ?? value;
  }

  function editor(context, draft) {
    const data = context || {};
    const control = (key, label) => {
      const choices = getChoices(key);
      const name = "ctx-" + key, value = data[key] == null ? "" : String(data[key]);
      if (choices) return `<label>${label}<select name="${name}">${options([["", "未知或不限制"], ...choices], value)}</select></label>`;
      const number = numbers[key];
      const type = number ? "number" : key.startsWith("executed_") ? "date" : "text";
      const constraints = number ? `min="${number[0]}" max="${number[1]}" step="${number[2]}"` : 'maxlength="400"';
      return `<label>${label}<input name="${name}" type="${type}" value="${h(value)}" ${constraints}></label>`;
    };
    const refs = key => {
      const entries = [...(data.evidence?.[key] || [])];
      if (entries.length < 4) entries.push({});
      return `<div><label>${labels[key]}</label>${entries.map(ref => `<div class="reference-row">
        <input type="number" min="1" max="80" placeholder="序号" aria-label="${labels[key]}的依据序号" data-ctx-turn="${key}" value="${h(ref.turn)}">
        <input type="text" maxlength="1800" placeholder="逐字引用" aria-label="${labels[key]}的原文" data-ctx-quote="${key}" value="${h(ref.quote)}">
      </div>`).join("")}</div>`;
    };
    return `<details id="context-editor" ${context ? "open" : ""}><summary>适用条件与实际执行</summary>
      <p class="help">来源门店由当前身份确定。未知项可以留空；请区分必须满足的条件和一般偏好。</p>
      <div class="fields context-fields">${Object.entries(labels).map(([key, label]) => control(key, label)).join("")}</div>
      <details><summary>核对经营条件的原文依据</summary>
        <div class="evidence-editor">${Object.keys(labels).map(refs).join("")}</div>
      </details>
      <div id="history-preview" class="help" aria-live="polite"></div>
      <label class="confirmation"><input type="checkbox" name="link_history" ${draft.link_history ? "checked" : ""} disabled>确认关联这些历史经营记录</label>
    </details>
    <label class="confirmation"><input type="checkbox" name="allow_share">允许其他区域的经理查看本版本的摘要及适用条件</label>`;
  }

  function contextPayload(form, evidence = true) {
    const data = {evidence: {}};
    for (const key of Object.keys(labels)) {
      const value = form.elements["ctx-" + key].value.trim();
      if (!value) continue;
      data[key] = numbers[key] ? Number(value) : key === "combined_marketing" ? value === "true" : value;
      if (!evidence) continue;
      const turns = [...form.querySelectorAll('[data-ctx-turn="' + key + '"]')];
      const refs = [...form.querySelectorAll('[data-ctx-quote="' + key + '"]')];
      for (let index=0; index<turns.length; index++) {
        const turn = turns[index].value, quote = refs[index].value.trim();
        if (!turn && !quote) continue;
        if (!turn || !quote) throw new Error(labels[key] + "的依据需同时填写序号与引文。");
        (data.evidence[key] ??= []).push({turn: Number(turn), quote});
      }
    }
    return Object.keys(data).length > 1 ? data : null;
  }

  function historyStatus(match, caption = "") {
    if (!match) return '<p class="help">未关联历史记录 · 待验证</p>';
    const evidence = match.evidence || {};
    return `<div data-history-status="${h(match.status)}">
      <p><strong class="pill ${match.effect_sample ? "good" : ""}">${h(match.status_label)}</strong> ${h(caption)}
        ${match.days ? " · " + h(match.start) + " 至 " + h(match.end) + " · " + match.days + " 个商品日 · 销售 " + money(match.revenue_cents) + " · 毛利 " + money(match.profit_cents) : ""}</p>
      <ul>${(match.reasons || []).map(message => "<li>" + h(message) + "</li>").join("")}</ul>
      ${match.days ? `<p class="help">已执行匹配活动 ${evidence.implemented_ids?.length || 0} 条 · 未执行对照 ${evidence.control_ids?.length || 0} 条
         · 组合活动 ${evidence.concurrent_ids?.length || 0} 条 · 已核价格 ${evidence.price_days_checked || 0} 天
         ${evidence.implemented_ids?.length ? " · 活动编号 " + h(evidence.implemented_ids.join("、")) : ""}</p>` : ""}
      <p class="help">${match.effect_sample ? "符合后续样本候选条件，经营效果仍待验证。" : "该结果不能作为策略效果估计样本，经验仍可按待验证状态保存。"}</p>
    </div>`;
  }

  let historyPreview;

  function stopHistoryPreview() {
    historyPreview?.stop();
  }

  function resumeHistoryPreview(form) {
    if (historyPreview?.form === form) historyPreview.refresh(false);
  }

  function linkEditor(form) {
    stopHistoryPreview();
    const draftId = state.draft.id, generation = state.generation;
    let serial = 0, timer, controller;
    const stop = () => {
      serial += 1;
      clearTimeout(timer);
      controller?.abort();
      controller = null;
    };
    const current = request => request === serial && form.isConnected && !state.waiting &&
      page() === "interview" && manager() && state.draft?.id === draftId &&
      state.draft.state === "review" && state.generation === generation;
    const status = $("history-preview"), confirm = form.elements.link_history;
    const preview = async (request, context, experience) => {
      if (!current(request)) return;
      controller = new AbortController();
      try {
        const match = await api("/experience-history-preview", {scope: scope(), business_context: context, experience,
          draft_id: draftId, note: form.elements.note.value.trim() || null}, controller.signal);
        if (!current(request)) return;
        confirm.disabled = !match.can_link;
        if (confirm.disabled) confirm.checked = false;
        status.innerHTML = historyStatus(match, "合成历史预览，保存前以服务端复核为准");
      } catch (error) {
        if (error.name !== "AbortError" && current(request)) status.textContent = error.message;
      }
    };
    const refresh = changed => {
      stop();
      const request = serial;
      if (!current(request)) return;
      const context = contextPayload(form, false);
      confirm.disabled = true;
      if (changed) confirm.checked = false;
      if (!context?.product_id || !context.executed_from || !context.executed_to) {
        status.textContent = "选择标准商品并填写实际执行日期后，可预览同一门店的历史记录。";
        return;
      }
      const field = key => form.elements[key].disabled ? null : form.elements[key].value.trim() || null;
      const num = key => field(key) === null ? null : Number(field(key));
      const text = (key, min) => (field(key)?.length || 0) >= min ? field(key) : null;
      const experience = {title: text("title", 2), product: field("product"), category: field("category"), action: text("action", 2),
        trigger: field("trigger"), limitations: field("limitations"), scenario: field("scenario"),
        strategy_type: field("strategy_type"), execution_status: field("execution_status"),
        discount_pct: num("discount_pct"), markdown_amount: num("markdown_amount")};
      status.textContent = "正在核对门店历史记录…";
      timer = setTimeout(() => void preview(request, context, experience), 170);
    };
    const relevant = ["title", "product", "category", "action", "trigger", "limitations", "scenario", "note", "strategy_type", "execution_status", "discount_pct",
                      "markdown_amount", ...Object.keys(labels).map(key => "ctx-" + key)];
    form.addEventListener("input", event => {
      if (relevant.includes(event.target.name)) refresh(true);
    });
    historyPreview = {form, stop, refresh};
    refresh(false);
  }

  function contextDetails(context) {
    const items = Object.entries(context || {}).filter(([key, val]) => key in labels && val != null);
    return items.length ? `<dl class="detail-values">${items.map(([key, value]) =>
      `<div><dt>${labels[key]}</dt><dd>${h(valueLabel(key, value))}</dd></div>`).join("")}</dl>` : "";
  }

  function detail(record) {
    const context = record.experience.business_context, link = record.historical_link;
    const evidence = Object.entries(context?.evidence || {}).flatMap(([key, refs]) => refs.map(ref =>
      `<div class="quote-line"><strong>${labels[key]} · #${ref.turn}</strong>${h(ref.quote)}</div>`)).join("");
    return (context || link || record.allow_share) ? `<details open><summary>适用条件与历史关联</summary>
      ${contextDetails(context)}
      <div id="linked-history">${historyStatus(link || record.history_review,
        link ? "已关联合成历史" : "尚未关联")}</div>
      ${record.allow_share ? '<p class="help">本版本已允许跨区域共享。</p>' : ""}
      ${evidence ? '<div class="quotes">' + evidence + '</div>' : ""}
    </details>` : "";
  }

  function sharedPanel() {
    if (manager()) return "";
    const regions = state.config.regions.filter(region => region.id !== state.region.id);
    const select = (key, label, choices) => `<label>${label}<select name="${key}">${options([["", "全部"], ...choices])}</select></label>`;
    return `<details class="shared-panel"><summary>跨区域共享经验</summary>
      <p class="help">只显示来源店长批准的版本摘要和适用条件。</p>
      <form id="shared-filters" class="filters">
      ${select("region","来源区域",regions.map(region => [region.id, region.name]))}
      ${select("store_id","来源门店",regions.flatMap(region => region.stores.map(s => [s.id, s.name])))}
      ${select("category","标准品类",getChoices("category_id"))}
      ${select("strategy_type","营销策略",[...Object.entries(strategyLabels), ["display","商品陈列"], ["cross_sell","关联销售"], ["inventory","库存管理"], ["service","顾客服务"]])}
      ${select("goal","目标",Object.entries(goals))}
      ${select("verification","验证状态",[["待验证","待验证"]])}
      <button class="button secondary" type="submit">检索共享经验</button></form>
      <div id="shared-results" aria-live="polite"></div>
    </details>`;
  }

  function bindSharing() {
    const form = $("shared-filters");
    if (!form) return;
    let serial = 0;
    form.onsubmit = async event => {
      event.preventDefault();
      const request = ++serial;
      const output = $("shared-results");
      output.innerHTML = '<p class="help">正在检索共享经验…</p>';
      try {
        const values = Object.fromEntries([...new FormData(form)].filter(([, value]) => value));
        const rows = await api("/shared-strategies", {scope: scope(), ...values});
        if (request !== serial || !form.isConnected) return;
        output.innerHTML = rows.map(item => `<article class="shared-record"><h3>${h(item.title)}</h3>
          <p class="meta">${h(item.region_name)} · ${h(item.store_name)} · ${h(item.manager_name)} · V${item.version} · ${h(item.verification)}</p>
          <p>${h(item.action)}</p><p class="help">${h([item.scenario, item.trigger, item.limitations].filter(Boolean).join(" · "))}</p>
          ${contextDetails(item.business_context)}</article>`).join("") || '<p class="empty">没有符合条件的共享经验。</p>';
      } catch (error) {
        if (request === serial && form.isConnected) output.textContent = error.message;
      }
    };
  }

  return {target, panel, bindProfile, editor, linkEditor, stopHistoryPreview, resumeHistoryPreview, contextPayload, detail, sharedPanel, bindSharing};
})();

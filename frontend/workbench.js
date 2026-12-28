"use strict";

const workbench = (() => {
  const configurations = new Map();
  const goals = {profit: "优先提高毛利润", inventory: "优先消化库存", revenue: "优先提高销售额"};
  const money = value => value === null ? "—" : "¥" + Number(value).toLocaleString("zh-CN", {maximumFractionDigits: 2});
  const number = value => Number(value).toLocaleString("zh-CN", {maximumFractionDigits: 2});
  const percentage = value => value === null ? "—" : number(value) + "%";
  const stores = ["门店 A", "门店 B", "门店 C"];
  const colors = ["#647974", "#197457", "#38649c"];
  const html = escapeHTML;
  const active = (route, generation) => page() === route && generation === state.generation;
  const keyOf = item => item.id + "@" + item.version;
  const diff = (value, formatter) => value === null ? "—" : (value > 0 ? "+" : value < 0 ? "−" : "") + formatter(Math.abs(value));
  const sourceLabel = source => source ? storesLabel(source) : "维持原价";
  const storesLabel = source => source.strategy_type === "unit_discount" ? percentage(source.discount_pct) + " 实付" : "直降 " + money(source.markdown_amount);
  const origin = source => source.store_name + " · " + source.manager_name + " · " + source.id + " V" + source.version;

  function settings() {
    const previous = configurations.get(state.region.id);
    const target = enterpriseUI.target();
    if (!previous || previous.target !== target) {
      if (previous) clearTimeout(previous.timer);
      configurations.set(state.region.id, {
        target, demand: "", goal: "profit", product: state.region.id === "east" ? "通勤风衣" : "羽绒服",
        days: 7, original_price: 200, unit_cost: 120, stock: 100, baseline_sales: 50,
        picked: ["", ""], rates: [20, 20], options: [], analysis: null, result: null,
        serial: 0, timer: null, matchSerial: 0, needsMatch: false, matchPending: false, explored: new Set(),
      });
    }
    return configurations.get(state.region.id);
  }

  function inputFor(config) {
    const parameters = Object.fromEntries(["product", "days", "original_price", "unit_cost", "stock", "baseline_sales"]
      .map(key => [key, config[key]]));
    return {
      goal: config.goal, demand: config.demand, parameters,
      strategies: config.picked.flatMap((key, index) => {
        const policy = config.options.find(item => keyOf(item) === key);
        return policy ? [{experience_id: policy.id, version: policy.version, uplift: config.rates[index],
          exploration_confirmed: !policy.matched && config.explored.has(key)}] : [];
      }),
    };
  }

  function param(config, field, label, min, max, step = 1) {
    return `<label>${label}<input id="param-${field}" name="${field}" value="${html(config[field])}"
      ${min === undefined ? 'type="text" maxlength="80"' : `type="number" min="${min}" max="${max}" step="${step}"`} required></label>`;
  }

  function bindProfile() {
    smartUI.bind();
    enterpriseUI.bindProfile(() => {
      if (state.progress) state.generation += 1;
      render();
    });
  }

  function simulation() {
    const generation = state.generation;
    const smartPanel = smartUI.panel();
    if (!state.progress) {
      $("content").innerHTML = smartPanel + enterpriseUI.panel() + '<p class="empty">正在核验区域开放条件…</p>';
      bindProfile();
      return;
    }
    if (!state.progress.open) {
      $("content").innerHTML = smartPanel + enterpriseUI.panel() + `<div class="placeholder-page"><h2>区域模拟尚未开放</h2>
        <p>满足已贡献门店、已确认经验和可推演经验三项条件后即可使用工作台。</p>
        <a class="button secondary" href="#library">查看区域经验库</a></div>`;
      bindProfile();
      return;
    }

    const config = settings();
    $("content").innerHTML = `<div class="workbench">${smartPanel}${enterpriseUI.panel()}
      <details class="smart-manual" open><summary>自定义假设推演</summary>
      <section class="surface" aria-labelledby="planning-title">
        <div class="surface-head"><div><h2 id="planning-title">经营方案</h2>
          <p>使用相同的初始经营条件，对比原价与区域门店策略。</p></div><span class="pill good">情景模拟</span></div>
        <form id="plan-form">
          <div class="plan-inputs">
            <label class="demand-field">经营需求<textarea name="demand" maxlength="500" rows="2" placeholder="例如：希望消化羽绒服库存，同时尽量保住毛利润。">${html(config.demand)}</textarea></label>
            <label>经营目标<select name="goal" id="simulation-goal">${options(Object.entries(goals), config.goal)}</select></label>
            <label class="match-action"><button class="button" id="match-strategies" type="button">匹配区域策略</button></label>
          </div>
          <div class="parameter-grid">
            ${param(config, "product", "商品或品类")}${param(config, "days", "周期（天）", 1, 365)}
            ${param(config, "original_price", "原价（元）", .01, 1000000, .01)}${param(config, "unit_cost", "单件成本（元）", 0, 1000000, .01)}
            ${param(config, "stock", "期初库存（件）", 0, 1000000)}${param(config, "baseline_sales", "基准销量（件）", 0, 1000000)}
          </div>
        </form>
        <p class="help" id="match-feedback" role="status">正在读取区域策略…</p>
        <div id="policy-controls" class="policy-grid"></div>
      </section>
      <section class="surface" aria-labelledby="comparison-title">
        <div class="surface-head"><div><h2 id="comparison-title">平行门店对比</h2><p>销量源于人工假设，毛利润仅计商品成本。</p></div>
          <button class="button secondary" id="save-simulation" type="button" ${manager() ? 'disabled title="区域经理可保存"' : ""}>保存本次模拟</button></div>
        <p id="simulation-feedback" class="banner error" hidden></p>
        <div id="store-results" class="store-grid"><p class="empty">正在计算…</p></div>
        <div id="profit-notes" class="insights"></div>
      </section>
      <div class="workbench-charts">
        <section class="surface"><div class="surface-head"><div><h2>毛利润敏感性</h2><p>比较不同销量假设，虚线表示原价组毛利润。</p></div></div><div id="sensitivity-chart"></div></section>
        <section class="surface"><div class="surface-head"><div><h2>经营指标对比</h2><p>销售额、商品毛利润和剩余库存分别使用独立刻度。</p></div></div><div id="comparison-chart"></div></section>
      </div>
      <section class="surface"><div class="surface-head"><div><h2>AI 经营分析</h2><p>结合当前计算结果与策略来源解读取舍。</p></div>
        <button type="button" class="button secondary" id="analyze-simulation">AI 经营分析</button></div>
        <div id="analysis-output"><p class="help">点击后生成。调整参数会清除旧分析。</p></div>
      </section>
      <section class="surface"><details id="simulation-history"><summary>模拟历史</summary><div id="history-list"></div><div id="history-detail"></div></details></section>
      </details>
    </div>`;
    bindProfile();
    const form = $("plan-form");
    form.onsubmit = event => event.preventDefault();
    form.addEventListener("input", event => {
      const field = event.target;
      if (!field.name) return;
      config[field.name] = field.type === "number" ? (field.value === "" ? null : field.valueAsNumber) : field.value;
      if (["product", "demand", "goal"].includes(field.name)) {
        config.matchSerial += 1;
        config.matchPending = false;
        config.needsMatch = true;
        config.picked = ["", ""];
        config.options = [];
        config.explored.clear();
        $("match-feedback").textContent = "商品、需求或目标已改变，请重新匹配区域策略。";
        paintPolicies(config, generation);
      }
      changed(config, generation);
    });
    $("match-strategies").onclick = () => void loadStrategies(config, generation, true);
    $("analyze-simulation").onclick = () => void analyze(config, generation);
    $("save-simulation").onclick = () => void save(config, generation);
    $("simulation-history").addEventListener("toggle", () => {
      if ($("simulation-history")?.open) void loadHistory(generation);
    });
    paintPolicies(config, generation);
    if (config.needsMatch) {
      $("match-feedback").textContent = "请重新匹配区域策略。";
      changed(config, generation);
    } else {
      void loadStrategies(config, generation, !config.options.length);
    }
  }

  async function loadStrategies(config, generation, automatic) {
    const feedback = $("match-feedback");
    if (!feedback) return;
    const serial = ++config.matchSerial;
    config.matchPending = true;
    feedback.textContent = "正在匹配当前区域经验…";
    changed(config, generation);
    try {
      const query = new URLSearchParams({product: config.product, demand: config.demand, goal: config.goal});
      const found = await api(regionPath() + "/strategies?" + query);
      if (!active("simulation", generation) || serial !== config.matchSerial) return;
      config.matchPending = false;
      config.needsMatch = false;
      config.options = found;
      config.picked = config.picked.map(key => found.some(item => keyOf(item) === key) ? key : "");
      if (automatic) {
        const matches = found.filter(item => item.matched);
        config.explored.clear();
        config.picked = [keyOfOptional(matches[0]), keyOfOptional(matches[1])];
      }
      const count = found.filter(item => item.matched).length;
      feedback.textContent = count ? "当前区域命中 " + count + " 条经验，可手动更换。请核对适用条件与限制。"
        : "未找到匹配商品的经验。可查看区域可用候选并手动确认，或更换商品。";
      paintPolicies(config, generation);
      changed(config, generation);
    } catch (error) {
      if (active("simulation", generation) && serial === config.matchSerial) {
        config.matchPending = false;
        config.needsMatch = true;
        feedback.textContent = error.message;
        changed(config, generation);
      }
    }
  }

  function keyOfOptional(source) { return source ? keyOf(source) : ""; }

  function paintPolicies(config, generation) {
    $("policy-controls").innerHTML = config.picked.map((key, index) => {
      const source = config.options.find(item => keyOf(item) === key);
      const choices = config.options.filter(item => keyOf(item) !== config.picked[1 - index])
        .map(item => [keyOf(item), item.title + " · " + storesLabel(item) + (item.matched ? "" : "（探索）")]);
      return `<article class="policy-choice"><label>${stores[index + 1]}策略<select id="policy-${index}" data-policy="${index}">
        ${options([["", "选择经营策略"], ...choices], key)}</select></label>
        ${source ? `<div class="strategy-meta"><strong>${html(source.action)}</strong>
        <p>${html(source.match_reason)}</p><p>场景：${html(source.scenario || "未登记")} · 条件：${html(source.trigger || "未登记")}</p>
        <p>限制：${html(source.limitations || "未登记")}</p>
        <button type="button" class="text-button" data-origin="${index}">${html(origin(source))}</button></div>` : ""}
        ${source && !source.matched ? `<div class="exploration banner">
          <p>探索性模拟：${html(source.match_reason)}。结果不代表商品适用或真实成效。</p>
          <label><input type="checkbox" id="explore-${index}" ${config.explored.has(key) ? "checked" : ""}>我已核对风险，继续探索</label>
        </div>` : ""}
        <label class="slider-caption">假设销量变化率（%）<input id="rate-value-${index}" type="number" min="-100" max="150" step=".01"
          value="${html(config.rates[index])}" ${source ? "" : "disabled"}></label>
        <input id="rate-range-${index}" type="range" aria-label="${stores[index + 1]}假设销量变化率"
          min="-100" max="150" step="1" value="${html(config.rates[index])}" ${source ? "" : "disabled"}></article>`;
    }).join("");
    config.picked.forEach((key, index) => {
      $("policy-" + index).onchange = event => {
        config.picked[index] = event.target.value;
        if (!config.picked[0] && config.picked[1]) {
          config.picked = [config.picked[1], ""];
          config.rates = [config.rates[1], 20];
        }
        paintPolicies(config, generation);
        changed(config, generation);
      };
      const source = config.options.find(item => keyOf(item) === key);
      const originButton = document.querySelector(`[data-origin="${index}"]`);
      if (originButton && source) originButton.onclick = () => void showDetail(source.id, source.version);
      const exploration = $("explore-" + index);
      if (exploration) exploration.onchange = event => {
        if (event.target.checked) config.explored.add(key);
        else config.explored.delete(key);
        changed(config, generation);
      };
      const slider = $("rate-range-" + index);
      const box = $("rate-value-" + index);
      slider.oninput = () => {
        box.value = slider.value;
        config.rates[index] = Number(slider.value);
        changed(config, generation);
      };
      box.oninput = () => {
        config.rates[index] = box.value === "" ? null : box.valueAsNumber;
        slider.value = box.value;
        changed(config, generation);
      };
    });
  }

  function changed(config, generation) {
    const serial = ++config.serial;
    clearTimeout(config.timer);
    config.analysis = null;
    config.result = null;
    $("analysis-output").innerHTML = '<p class="help">参数已更新，可点击重新分析。</p>';
    $("analyze-simulation").disabled = true;
    $("save-simulation").disabled = true;
    if (config.matchPending || config.needsMatch) {
      invalidPreview(config.matchPending ? "正在匹配策略，暂不能分析或保存。" : "请重新匹配后选择策略。");
      return;
    }
    if (config.stock !== null && config.baseline_sales !== null && config.baseline_sales > config.stock) {
      invalidPreview("基准销量不能超过期初库存。");
      return;
    }
    if (config.picked.some(key => key && !config.options.find(item => keyOf(item) === key)?.matched && !config.explored.has(key))) {
      invalidPreview("请先确认不匹配策略的探索风险。");
      return;
    }
    if (!$("plan-form").checkValidity()) {
      invalidPreview("请完整填写有效的经营参数。");
      return;
    }
    config.timer = setTimeout(async () => {
      if (!active("simulation", generation) || serial !== config.serial) return;
      try {
        const result = await api("/operations/preview", {scope: scope(), simulation: inputFor(config)});
        if (!active("simulation", generation) || serial !== config.serial) return;
        config.result = result;
        $("simulation-feedback").hidden = true;
        paintResult(result.result);
        $("analyze-simulation").disabled = result.result.stores.length < 2;
        $("save-simulation").disabled = manager() || result.result.stores.length < 2;
      } catch (error) {
        if (active("simulation", generation) && serial === config.serial) invalidPreview(error.message);
      }
    }, 110);
  }

  function invalidPreview(message) {
    $("simulation-feedback").textContent = message;
    $("simulation-feedback").hidden = false;
    for (const id of ["store-results", "profit-notes", "sensitivity-chart", "comparison-chart"]) $(id).textContent = "";
  }

  function paintResult(result) {
    $("store-results").innerHTML = result.stores.map((item, index) => `<article class="store-card" id="store-card-${index}" data-profit="${item.gross_profit}" data-revenue="${item.revenue}">
      <p class="store-caption"><span style="--marker:${colors[index]}"></span>${stores[index]}${index === 0 ? " · 对照组" : ""}</p>
      <h3>${html(sourceLabel(item.source))}</h3>
      ${item.source?.exploration_risk ? '<p class="help">探索情景 · ' + html(item.source.exploration_risk) + '</p>' : ""}
      ${item.source ? `<p class="help">${html(item.source.title)} · ${html(origin(item.source))}</p>` : '<p class="help">使用原价和基准销量</p>'}
      <div class="gross-figure"><small>商品毛利润</small><strong>${money(item.gross_profit)}</strong>
      ${item.source ? `<small class="${item.delta.gross_profit < 0 ? "loss" : "gain"}" data-gross-delta>${diff(item.delta.gross_profit, money)} 较对照</small>` : ""}</div>
      <dl class="store-metrics">
      ${[["实际售价", money(item.price)], ["模拟销量", number(item.sales) + " 件"], ["销售额", money(item.revenue)],
        ["毛利率", percentage(item.margin)], ["剩余库存", number(item.remaining) + " 件"], ["库存消化率", percentage(item.sell_through)]]
        .map(([label, value]) => `<div><dt>${label}</dt><dd>${value}</dd></div>`).join("")}</dl></article>`).join("");
    $("profit-notes").innerHTML = result.stores.slice(1).map((item, index) =>
      `<div class="insight" data-threshold="${item.threshold.units ?? ""}"><strong>${stores[index + 1]}</strong>
        <p>${html(result.facts.strategies[item.key])}</p></div>`).join("");
    paintCharts(result);
  }

  function paintCharts(result) {
    const {series, baseline_profit: baseline, inventory_cap_at: cap, min, max} = result.sensitivity;
    if (!series.length) {
      $("sensitivity-chart").innerHTML = '<p class="empty">选择策略后显示毛利润曲线。</p>';
    } else {
      const x = rate => 65 + (rate - min) / (max - min) * 495;
      const values = [baseline, ...series.flatMap(item => item.points.map(point => point.gross_profit))];
      const lo = Math.min(0, ...values);
      const hi = Math.max(...values, lo + 1);
      const y = value => 208 - (value - lo) / (hi - lo) * 168;
      const grid = [0, .25, .5, .75, 1].map(fraction => {
        const value = lo + fraction * (hi - lo);
        return `<line x1="65" x2="560" y1="${y(value)}" y2="${y(value)}" class="chart-gridline"/>
          <text x="59" y="${y(value) + 4}" text-anchor="end">${number(Math.round(value))}</text>`;
      }).join("");
      const axes = [min, -50, 0, 50, 100, max].map(rate =>
        `<text x="${x(rate)}" y="232" text-anchor="middle">${rate}%</text>`).join("");
      const lines = series.map((line, index) => {
        const row = result.stores[index + 1];
        const threshold = row.threshold;
        const selected = line.points.find(point => point.uplift === row.uplift);
        const target = line.points.find(point => point.uplift === line.target_at);
        const marker = target ?
          `<circle class="target-point" data-rate="${target.uplift}" cx="${x(target.uplift)}" cy="${y(target.gross_profit)}" r="5" fill="white" stroke="${colors[index + 1]}" stroke-width="2">
            <title>假设变化率 ${target.uplift}% 时达到 ${threshold.units} 件</title></circle>` : "";
        return `<polyline class="sensitivity-line" data-key="${html(line.key)}" points="${line.points.map(point => x(point.uplift) + "," + y(point.gross_profit)).join(" ")}"
          stroke="${colors[index + 1]}" stroke-width="3" fill="none"/>${marker}
          <circle class="selected-point" data-gross="${row.gross_profit}" cx="${x(row.uplift)}" cy="${y(selected.gross_profit)}" r="5" fill="${colors[index + 1]}"><title>当前：${money(row.gross_profit)}</title></circle>`;
      }).join("");
      const capMark = cap !== null && cap >= min && cap <= max ?
        `<line class="inventory-cap" data-rate="${cap}" x1="${x(cap)}" x2="${x(cap)}" y1="27" y2="208" stroke="#8f6a43" stroke-dasharray="3 4"/>
          <text x="${Math.min(x(cap), 528)}" y="21" text-anchor="middle">库存封顶 ${cap}%</text>` : "";
      $("sensitivity-chart").innerHTML = `<svg viewBox="0 0 585 247" role="img" aria-label="毛利润与假设销量变化率曲线">
        ${grid}${axes}<line x1="65" x2="560" y1="${y(baseline)}" y2="${y(baseline)}" stroke="#647974" stroke-dasharray="6 4"/>
        ${capMark}${lines}</svg><div class="chart-key"><span>虚线：对照毛利润</span><span>实点：当前假设</span><span>空心点：达标销量</span></div>`;
    }
    const bars = [["销售额", "revenue", money], ["商品毛利润", "gross_profit", money], ["剩余库存", "remaining", value => number(value) + " 件"]];
    $("comparison-chart").innerHTML = bars.map(([label, key, format]) => {
      const max = Math.max(1, ...result.stores.map(row => Math.abs(row[key])));
      return `<div class="bar-group"><strong>${label}</strong>${result.stores.map((row, index) =>
        `<div class="bar-row"><span>${"ABC"[index]}</span><div class="bar-track"><i style="--bar:${Math.abs(row[key]) / max * 100}%;--color:${row[key] < 0 ? "#a44241" : colors[index]}"></i></div><b>${format(row[key])}</b></div>`
      ).join("")}</div>`;
    }).join("");
  }

  async function analyze(config, generation) {
    if (!config.result) return;
    const serial = config.serial;
    $("analyze-simulation").disabled = true;
    $("analysis-output").innerHTML = '<p class="help">正在请求 DeepSeek 解释当前策略…</p>';
    try {
      const response = await api("/operations/analyze", {scope: scope(), simulation: inputFor(config)});
      if (!active("simulation", generation) || serial !== config.serial || response.fingerprint !== config.result?.fingerprint) return;
      config.analysis = response.analysis;
      paintAnalysis(response.analysis, config.result.result, $("analysis-output"));
    } catch (error) {
      if (active("simulation", generation) && serial === config.serial) $("analysis-output").innerHTML = '<p class="banner error">' + html(error.message) + "</p>";
    } finally {
      if (active("simulation", generation) && serial === config.serial) $("analyze-simulation").disabled = false;
    }
  }

  function paintAnalysis(analysis, result, target) {
    target.innerHTML = `<div class="analysis-copy"><h3>经营计算与试点建议</h3><p>${html(result.facts.ranking)}</p>
      ${analysis.scenarios.map(item => {
        const resultRow = result.stores.find(row => row.key === item.key);
        return `<article><strong>${html(origin(resultRow.source))}</strong>
          <p>${html(result.facts.strategies[item.key])}</p>
          <p class="meta">销售额 ${money(resultRow.revenue)} · 商品毛利润 ${money(resultRow.gross_profit)}</p>
          <p><b>AI 风险：</b>${html(item.risk)}</p>${item.assumption ? "<p><b>AI 假设：</b>" + html(item.assumption) + "</p>" : ""}
          <p><b>AI 试点：</b>${html(item.trial)}</p></article>`;
      }).join("")}</div>`;
  }

  async function save(config, generation) {
    if (!config.result || config.result.result.stores.length < 2) return;
    const serial = config.serial;
    $("save-simulation").disabled = true;
    try {
      const record = await api("/operations/save", {scope: scope(), simulation: inputFor(config)});
      if (!active("simulation", generation) || serial !== config.serial) return;
      alertToast(record.duplicate ? "已存在相同模拟记录" : "已保存 " + record.id);
      $("simulation-history").open = true;
      await loadHistory(generation, record.id);
    } catch (error) {
      if (active("simulation", generation)) alertToast(error.message);
    } finally {
      if (active("simulation", generation) && serial === config.serial) $("save-simulation").disabled = manager();
    }
  }

  async function loadHistory(generation, selected) {
    try {
      const list = await api(regionPath() + "/simulations");
      if (!active("simulation", generation)) return;
      $("history-list").innerHTML = list.length ? list.map(item =>
        `<button class="button secondary" type="button" data-history="${html(item.id)}">${html(item.product)} · ${html(item.id)}</button>`
      ).join("") : '<p class="help">当前区域尚无已保存模拟。</p>';
      $("history-list").querySelectorAll("button").forEach(button => {
        button.onclick = () => void showRecord(generation, button.dataset.history);
      });
      if (selected) await showRecord(generation, selected);
    } catch (error) {
      if (active("simulation", generation)) alertToast(error.message);
    }
  }

  async function showRecord(generation, identifier) {
    try {
      const record = await api(regionPath() + "/simulations/" + identifier);
      if (!active("simulation", generation)) return;
      const data = record.input.parameters;
      $("history-detail").innerHTML = `<div class="history-snapshot"><h3>${html(record.id)} · ${html(data.product)}</h3>
        <p class="meta">${html(goals[record.input.goal])} · ${data.days} 天 · 原价 ${money(data.original_price)} · 成本 ${money(data.unit_cost)}
        · 期初 ${data.stock} 件 · 基准 ${data.baseline_sales} 件 · ${html(record.created_at)}</p>
        <ul>${record.result.stores.map(row => `<li>${row.source ? html(origin(row.source)) : "原价对照"}：
          销量 ${row.sales} 件 · 销售额 ${money(row.revenue)} · 商品毛利润 ${money(row.gross_profit)} · 剩余 ${row.remaining} 件
          ${row.source?.exploration_risk ? ' · 探索情景：' + html(row.source.exploration_risk) : ""}
          ${row.source ? pilotUI.entry(record,row,enterpriseUI.target()) : ""}</li>`).join("")}</ul>
        <div id="history-analysis"></div><button id="rerun-history" class="button secondary" type="button">使用历史参数重新推演</button></div>`;
      pilotUI.bindEntry($("history-detail"));
      if (record.analysis) paintAnalysis(record.analysis, record.result, $("history-analysis"));
      $("rerun-history").onclick = async () => {
        const config = settings();
        Object.assign(config, data, {goal: record.input.goal, demand: record.input.demand});
        await loadStrategies(config, generation, false);
        if (!active("simulation", generation)) return;
        config.picked = ["", ""];
        config.explored.clear();
        config.rates = [20, 20];
        record.input.strategies.forEach((item, index) => {
          const latest = config.options.find(source => source.id === item.experience_id);
          if (latest?.matched) config.picked[index] = keyOf(latest);
          config.rates[index] = Number(item.uplift);
        });
        simulation();
        alertToast("已载入历史参数，重新推演使用区域当前可用版本。");
      };
    } catch (error) {
      if (active("simulation", generation)) alertToast(error.message);
    }
  }

  return {simulation, contributions: () => renderContributions({routeActive: generation => active("contribution", generation), money, origin})};
})();

async function renderContributions({routeActive, money, origin}) {
  const generation = state.generation;
  const container = $("content");
  container.innerHTML = '<p class="empty">正在读取贡献与试点记录…</p>';
  const safe = escapeHTML;
  const region = regionPath();
  const status = {pending: "待复核", effective: "有效", ineffective: "无效", insufficient: "证据不足"};

  function dateFields() {
    return '<label>开始日期<input name="start" type="date" required></label><label>结束日期<input name="end" type="date" required></label>';
  }

  function trialCard(trial) {
    const row = trial.outcome;
    const editing = !["effective", "ineffective"].includes(trial.state) && (!manager() || scope().store_id === trial.store_id);
    const reviewing = !manager() && trial.state === "pending";
    return `<article class="trial-card" data-trial="${safe(trial.id)}"><div class="surface-head">
      <div><h3>${safe(trial.trial_store_name)} · ${safe(trial.id)}</h3><p>${safe(trial.experience_id)} V${trial.version} · 贡献：${safe(trial.contributor_store_name)} · ${safe(trial.contributor_name)}
      · ${safe(trial.start)} 至 ${safe(trial.end)}</p></div>
      <div class="trial-tags"><span class="pill">演示试点</span><span class="pill ${trial.state === "effective" ? "good" : ""}">${status[trial.state]}</span>
      ${trial.nominated_at ? '<span class="pill good">已提名</span>' : ""}</div></div>
      ${row ? '<p>扣除额外影响后的收益 <strong>' + money(trial.net_benefit) + "</strong> · 对照 "
        + money(row.control_profit) + " · 试点 " + money(row.trial_profit) + "</p>" : '<p class="help">尚未填写实际试点结果。</p>'}
      ${trial.review_note ? '<p class="help">复核说明：' + safe(trial.review_note) + "</p>" : ""}
      ${editing ? `<details><summary>填写试点结果</summary>
          <form class="trial-outcome">
            <div class="parameter-grid">
              ${[["control_profit","对照商品毛利润"],["trial_profit","试点商品毛利润"],["extra_cost","额外成本"],["return_impact","退货影响"]].map(([key,label]) =>
                `<label>${label}（元）<input name="${key}" required type="number" step=".01" ${key.endsWith("profit") ? "" : 'min="0"'} value="${safe(row?.[key] ?? (key.endsWith("profit") ? "" : 0))}"></label>`).join("")}
            </div><label class="notes-field">其他影响因素<textarea name="other_factors" maxlength="500">${safe(row?.other_factors || "")}</textarea></label>
            <button type="submit" class="button secondary">提交试点结果</button>
          </form></details>` : ""}
      ${reviewing ? `<details><summary>人工复核</summary><form class="trial-review">
          <div class="pilot-grid"><label>复核结论<select name="state" required>${options([["", "选择结论"], ["effective", "有效"], ["ineffective", "无效"], ["insufficient", "证据不足"]])}</select></label>
          <label>复核说明<input name="note" required minlength="2" maxlength="500" placeholder="说明依据及其他影响因素"></label></div>
          <button type="submit" class="button secondary">确认人工复核</button>
        </form></details>` : ""}
      ${trial.eligible && !trial.nominated_at && !manager() ? '<button type="button" class="button nominate">提名奖励候选</button>' : ""}
      </article>`;
  }

  async function refresh() {
    try {
      const [overview, simulations] = await Promise.all([api(region + "/contributions"), api(region + "/simulations")]);
      if (!routeActive(generation)) return;
      container.innerHTML = `<div class="workbench"><div id="verified-pilot-workspace"></div>
        <section class="surface"><div class="surface-head"><div><h2>贡献店长（旧版记录）</h2><p>模拟采用、试点采用和有效试点分别统计。</p></div></div>
          <div class="contributor-grid">${overview.contributors.filter(item=>!manager() || item.id===scope().store_id).map(item => `<article class="contributor">
            <div class="surface-head"><div><h3>${safe(item.manager_name)}</h3><p>${safe(item.name)}</p></div>
            <span class="pill ${item.nominations ? "good" : ""}">${item.nominations ? "已提名 " + item.nominations + " 项" : "暂无提名"}</span></div>
            <dl>${[["贡献经验",item.experiences],["模拟采用",item.adopted],["试点采用",item.pilots],["有效试点",item.effective]]
              .map(([label,value]) => `<div><dt>${label}</dt><dd>${value}</dd></div>`).join("")}</dl></article>`).join("")}
          </div></section>
        <section class="surface"><div class="surface-head"><div><h2>旧版试点登记</h2><p>旧版手填结果独立留档。需核验经营数据时，从已保存推演登记验证试点。</p></div><span class="pill">演示数据</span></div>
          ${manager() ? '<p class="help">切换为区域经理可登记试点。</p>' : !simulations.length ?
            '<p class="help">当前区域尚无已保存模拟。</p><a href="#simulation" class="button secondary">进入经营推演</a>' :
            `<form id="pilot-register"><div class="pilot-grid">
              <label>已保存模拟<select id="pilot-simulation" name="simulation_id" required>${options([["","选择模拟"], ...simulations.map(item => [item.id,item.product + " · " + item.id])])}</select></label>
              <label>采用策略<select id="pilot-strategy" name="strategy_key" required>${options([["","先选择模拟"]])}</select></label>
              <label>试用门店<select name="store_id" required>${options(state.region.stores.map(item => [item.id,item.name]))}</select></label>
              ${dateFields()}</div><button type="submit" class="button">登记试点</button></form>`}
          <p id="contribution-feedback" class="banner error" hidden></p>
        </section>
        <section class="surface"><div class="surface-head"><div><h2>旧版试点与复核</h2><p>历史手填复核及旧提名记录，不计入上方验证贡献或金额。</p></div></div>
          ${overview.trials.length ? '<div class="trial-list">' + overview.trials.filter(item=>!manager() || item.store_id===scope().store_id).map(trialCard).join("") + "</div>" :
            '<p class="empty">当前区域没有已登记的试点。</p>'}</section>
        </div>`;
      bind();
      void pilotUI.mount($("verified-pilot-workspace"));
    } catch (error) {
      if (routeActive(generation)) container.innerHTML = '<p class="banner error">' + safe(error.message) + "</p>";
    }
  }

  async function action(button, path, payload) {
    if (button.disabled || !routeActive(generation)) return;
    button.disabled = true;
    try {
      const result = await api(path, payload);
      if (!routeActive(generation)) return;
      alertToast(result.duplicate ? "已存在相同记录" : "已保存");
      await refresh();
    } catch (error) {
      if (routeActive(generation)) {
        $("contribution-feedback").textContent = error.message;
        $("contribution-feedback").hidden = false;
        alertToast(error.message);
      }
    } finally { button.disabled = false; }
  }

  function bind() {
    if ($("pilot-register")) {
      $("pilot-simulation").onchange = async event => {
        const selection = event.target.value;
        $("pilot-strategy").innerHTML = options([["","选择策略"]]);
        if (!selection) return;
        try {
          const record = await api(region + "/simulations/" + selection);
          if (!routeActive(generation) || $("pilot-simulation").value !== selection) return;
          $("pilot-strategy").innerHTML = options([["","选择策略"], ...record.result.stores
            .filter(row => row.source).map(row => [row.key, row.source.title + " · " + origin(row.source)])]);
        } catch (error) { if (routeActive(generation)) alertToast(error.message); }
      };
      $("pilot-register").onsubmit = event => {
        event.preventDefault();
        void action(event.submitter, "/pilots", {scope: scope(), trial: Object.fromEntries(new FormData(event.target))});
      };
    }
    container.querySelectorAll("[data-trial]").forEach(card => {
      const prefix = "/pilots/" + card.dataset.trial;
      const outcome = card.querySelector(".trial-outcome");
      const review = card.querySelector(".trial-review");
      const nominate = card.querySelector(".nominate");
      if (outcome) outcome.onsubmit = event => {
        event.preventDefault();
        void action(event.submitter, prefix + "/outcome", {scope: scope(), result: Object.fromEntries(new FormData(outcome))});
      };
      if (review) review.onsubmit = event => {
        event.preventDefault();
        void action(event.submitter, prefix + "/review", {scope: scope(), decision: Object.fromEntries(new FormData(review))});
      };
      if (nominate) nominate.onclick = () => void action(nominate, prefix + "/nominate", scope());
    });
  }

  await refresh();
}

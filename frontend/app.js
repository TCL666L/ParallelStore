"use strict";

const categories = ["价格促销", "商品陈列", "关联销售", "库存管理", "顾客服务", "其他"];
const fields = {
  title: "经验标题", category: "经验类型", product: "商品或品类", scenario: "适用场景",
  trigger: "触发条件", action: "经营动作", limitations: "限制条件",
  discount_pct: "折扣比例", markdown_amount: "直接降价金额", outcome: "经营结果",
};
const priceKeys = ["discount_pct", "markdown_amount"];
const strategyLabels = {
  unit_discount: "单件统一折扣", unit_markdown: "单件固定降价", threshold: "满额优惠",
  bundle: "多件优惠", gift: "买赠活动", other: "其他或不确定",
};
const executionLabels = {
  active: "已执行且当前适用", planned: "未执行或仅计划",
  cancelled: "已取消或已恢复原价", unknown: "不确定",
};
const transcriptRoles = {demo: "模拟资料", manager: "店长原文", assistant: "AI 追问", note: "人工依据"};
const $ = (id) => document.getElementById(id);
const state = {
  config: null, region: null, progress: null, draft: null, message: "", waiting: false,
  error: "", currentPage: "", generation: 0, listRequest: 0, detailRequest: 0, toastTimer: null,
  filters: {q: "", store: "", category: ""},
};

function escapeHTML(value) {
  return String(value ?? "").replace(/[&<>"']/g, ch => ({
    "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;",
  })[ch]);
}

async function api(path, payload, signal) {
  const result = await fetch("/api" + path, payload === undefined ? {signal} : {
    signal, method: "POST", headers: {"Content-Type": "application/json"}, body: JSON.stringify(payload),
  });
  const body = await result.json();
  if (!result.ok) {
    const error = new Error(typeof body.detail === "string" ? body.detail : "当前请求无法完成。");
    error.status = result.status;
    error.body = body;
    throw error;
  }
  return body;
}

function scope() {
  const store = state.region.stores.find(item => item.id === $("store").value);
  return {region: state.region.id, store_id: store.id, manager_id: store.manager_id, role: $("role").value};
}

function regionPath() { return "/regions/" + state.region.id; }
function draftPath(operation) { return "/drafts/" + state.draft.id + "/" + operation; }
function draftRequest() { return {scope: scope(), revision: state.draft.revision}; }
function storageKey() { return "parallelstore.draft." + $("store").value; }
function manager() { return $("role").value === "manager"; }
function page() {
  const route = location.hash.slice(1);
  return ["library", "simulation", "contribution"].includes(route) ? route : "interview";
}

function alertToast(text) {
  $("toast").textContent = text;
  $("toast").hidden = false;
  clearTimeout(state.toastTimer);
  state.toastTimer = setTimeout(() => { $("toast").hidden = true; }, 4500);
}

function setDraft(draft) {
  state.draft = draft && ["open", "review", "busy"].includes(draft.state) ? draft : null;
  if (state.draft) sessionStorage.setItem(storageKey(), state.draft.id);
  else sessionStorage.removeItem(storageKey());
}

function contextEnabled(enabled) {
  for (const id of ["region", "store", "role"]) $(id).disabled = !enabled;
}

function options(items, selected = "") {
  return items.map(([value, caption]) =>
    `<option value="${escapeHTML(value)}"${value === selected ? " selected" : ""}>${escapeHTML(caption)}</option>`
  ).join("");
}

function putStores() {
  $("store").innerHTML = options(state.region.stores.map(item => [item.id, item.name + " · " + item.manager_name]));
}

async function reloadContext() {
  enterpriseUI.stopHistoryPreview();
  const generation = ++state.generation;
  ++state.detailRequest;
  if ($("experience-dialog").open) $("experience-dialog").close();
  state.progress = null;
  state.draft = null;
  state.error = "";
  state.message = "";
  state.filters = {q: "", store: "", category: ""};
  contextEnabled(false);
  render();
  const key = storageKey();
  const id = manager() && sessionStorage.getItem(key);
  try {
    const results = await Promise.allSettled([
      api(regionPath() + "/progress"),
      id ? api("/drafts/" + id + "/resume", scope()) : Promise.resolve(null),
    ]);
    if (generation !== state.generation) return;
    if (results[0].status === "fulfilled") state.progress = results[0].value;
    else $("progress-note").textContent = "区域进度加载失败，请刷新页面重试。";
    if (id && results[1].status === "fulfilled") setDraft(results[1].value);
    if (id && results[1].status === "rejected") {
      if (results[1].reason.status === 404) sessionStorage.removeItem(key);
      else state.error = "草稿加载失败，请刷新页面重试。";
    }
  } finally {
    if (generation === state.generation) {
      contextEnabled(true);
      render();
    }
  }
}

async function refreshProgress() {
  const generation = state.generation;
  try {
    const progress = await api(regionPath() + "/progress");
    if (generation === state.generation) {
      state.progress = progress;
      paintProgress();
    }
  } catch {
    if (generation === state.generation) alertToast("更新成功。区域进度刷新失败，可重新选择区域。");
  }
}

function paintProgress() {
  if (!state.region) return;
  $("progress-region").textContent = state.region.name + " · " + state.region.climate;
  if (!state.progress) {
    $("progress-status").textContent = "加载中";
    $("progress-status").className = "pill";
    $("progress-list").innerHTML = "";
    $("progress-note").innerHTML = "";
    return;
  }
  const {open, criteria, reasons} = state.progress;
  $("progress-status").textContent = open ? "已开放" : "未开放";
  $("progress-status").className = "pill " + (open ? "good" : "wait");
  $("progress-list").innerHTML = criteria.map(item => `
    <div class="criterion"><div class="criterion-caption"><span>${escapeHTML(item.label)}</span>
      <span><strong>${item.count}</strong> / ${item.required} ${item.unit}</span></div>
      <meter aria-label="${escapeHTML(item.label)}" value="${Math.min(item.count, item.required)}" min="0" max="${item.required}"></meter>
    </div>`).join("");
  $("progress-note").innerHTML = open ? "三个开放条件均已满足。" :
    "<ul>" + reasons.map(reason => "<li>" + escapeHTML(reason) + "</li>").join("") + "</ul>";
}

function displayValue(key, value) {
  if (value === null || value === undefined || value === "") return "未知";
  return String(value) + (key === "discount_pct" ? "%" : key === "markdown_amount" ? " 元" : "");
}

function navMark(id, active) {
  if (active) $(id).setAttribute("aria-current", "page");
  else $(id).removeAttribute("aria-current");
}

function render() {
  if (page() !== "simulation") smartUI.dispose();
  enterpriseUI.stopHistoryPreview();
  if (!state.config || !state.region) return;
  const route = page();
  state.currentPage = route;
  const center = route === "interview" || route === "library";
  const headings = {
    interview: ["经验中心 / EXPERIENCE CENTER", "AI 经验中心", "把门店一线的经营做法，沉淀为可复核、可复用的区域经验。"],
    library: ["经验中心 / EXPERIENCE CENTER", "AI 经验中心", "把门店一线的经营做法，沉淀为可复核、可复用的区域经验。"],
    simulation: ["平行门店 / SIMULATION", "平行门店", "用同一组经营条件，比较不同策略的销售额、商品毛利润和库存。"],
    contribution: ["贡献与激励 / CONTRIBUTIONS", "贡献与激励", "查看门店经验采用、试点反馈和有效贡献。"],
  };
  [$("page-kicker").textContent, $("page-title").textContent, $("page-description").textContent] = headings[route];
  $("work-tabs").hidden = !center;
  $("top-manual").hidden = !center || !manager();
  $("top-manual").disabled = state.waiting || Boolean(state.draft);
  navMark("nav-center", center);
  navMark("nav-simulation", route === "simulation");
  navMark("nav-contribution", route === "contribution");
  navMark("tab-interview", route === "interview");
  navMark("tab-library", route === "library");
  paintProgress();
  if (route === "interview") {
    if (state.draft?.state === "review" && manager()) renderEditor();
    else renderInterview();
  }
  if (route === "library") renderLibrary();
  document.querySelector(".layout").classList.toggle("workbench-layout", route === "contribution" || (route === "simulation" && Boolean(state.progress?.open)));
  if (route === "simulation") workbench.simulation();
  if (route === "contribution") void workbench.contributions();
}

function renderInterview() {
  const draft = state.draft;
  const turns = draft?.transcript ?? [];
  const pendingTurn = turns.at(-1)?.role === "manager";
  const configured = state.config.model_configured;
  const busy = draft?.state === "busy";
  const allowed = manager() && configured && !state.waiting;
  $("content").innerHTML = `
    <div class="section-head"><div><h2>记录一线经营经验</h2><p>描述店里的实际做法，AI 会按需追问，生成可编辑的经验卡片。</p></div>
      <span class="pill">已追问 ${draft?.questions ?? 0} / 2 轮</span></div>
    ${configured ? "" : '<p class="banner" role="status">DeepSeek 尚未配置，可使用手工录入贡献经验。</p>'}
    ${manager() ? "" : '<p class="banner" role="status">区域经理演示身份可查看区域经验与开放进度。切换到店长身份后可录入和确认。</p>'}
    ${state.error ? '<p class="banner error" role="alert">' + escapeHTML(state.error) + '</p>' : ""}
    <div id="chat-window" class="chat-window" role="log" aria-label="访谈消息">${turns.length ?
      turns.map(turn => `<div class="chat-message ${escapeHTML(turn.role)}"><small>${transcriptRoles[turn.role]}</small>${escapeHTML(turn.text)}</div>`).join("") :
      '<div class="chat-empty"><div class="progress-icon" aria-hidden="true"><i></i><i></i><i></i></div><h3>今天想分享什么做法？</h3><p>从一个商品、一种客流变化，或一次陈列调整说起。</p><blockquote>例如：去年冬天羽绒服卖不动，我就打折了，效果还不错。</blockquote></div>'
    }${state.waiting ? '<p class="waiting" role="status">DeepSeek 正在处理本轮访谈…</p>' : ""}</div>
    <form class="composer" id="composer"><label class="help" for="chat-message">店长发言</label>
      <textarea id="chat-message" maxlength="1800" placeholder="描述一次实际的经营经历…" ${!allowed || pendingTurn || busy ? "disabled" : ""}>${escapeHTML(state.message)}</textarea>
      <div class="actions"><div class="action-group">
      <button type="button" class="button quiet" id="restart" ${!draft || state.waiting || busy ? "disabled" : ""}>重新开始</button>
      <button type="button" class="button quiet" id="finish" ${!turns.length || !allowed || busy ? "disabled" : ""}>跳过追问 / 结束访谈</button>
      ${turns.length ? `<button type="button" class="button quiet" id="switch-manual" ${state.waiting || busy ? "disabled" : ""}>手工整理</button>` : ""}
      </div><div class="action-group">
      ${busy && !state.waiting ? '<button type="button" class="button secondary" id="resume">刷新访谈状态</button>' : ""}
      ${!configured && manager() && !draft ? '<button type="button" class="button secondary" id="inline-manual">手工录入</button>' : ""}
      <button type="submit" class="button" ${!allowed || busy ? "disabled" : ""}>${pendingTurn ? "重试本轮" : "发送给 AI"}</button></div></div>
    </form>`;
  const chat = $("chat-window");
  chat.scrollTop = chat.scrollHeight;
  $("chat-message").addEventListener("input", event => { state.message = event.target.value; });
  $("composer").addEventListener("submit", event => {
    event.preventDefault();
    const content = pendingTurn ? turns.at(-1).text : state.message.trim();
    if (!content) { $("chat-message").focus(); return; }
    void sendInterview("reply", content);
  });
  $("finish").onclick = () => void sendInterview("finish");
  $("restart").onclick = () => void draftAction("cancel");
  if ($("switch-manual")) $("switch-manual").onclick = () => void draftAction("manual");
  if ($("inline-manual")) $("inline-manual").onclick = () => void newManual();
  if ($("resume")) $("resume").onclick = () => void reloadContext();
}

async function sendInterview(operation, message) {
  if (state.waiting || !manager()) return;
  state.waiting = true;
  state.error = "";
  contextEnabled(false);
  render();
  try {
    if (!state.draft) setDraft(await api("/drafts", {scope: scope(), mode: "interview"}));
    const result = await api(draftPath("interview"), {...draftRequest(), operation, message});
    state.message = "";
    setDraft(result);
  } catch (error) {
    if (error.body?.draft) {
      state.message = "";
      setDraft(error.body.draft);
    }
    state.error = error.message;
  } finally {
    state.waiting = false;
    contextEnabled(true);
    render();
  }
}

async function draftAction(operation) {
  if (state.waiting || !state.draft) return;
  enterpriseUI.stopHistoryPreview();
  state.waiting = true;
  contextEnabled(false);
  try {
    setDraft(await api(draftPath(operation), draftRequest()));
    state.message = "";
    state.error = "";
    if (operation === "cancel") alertToast("草稿已取消。");
  } catch (error) {
    alertToast(error.message);
  } finally {
    state.waiting = false;
    contextEnabled(true);
    render();
  }
}

async function newManual(experienceId) {
  if (state.waiting || !manager()) return;
  if (state.draft) {
    location.hash = "interview";
    alertToast("请先确认或取消当前草稿。");
    return;
  }
  state.waiting = true;
  contextEnabled(false);
  try {
    const draft = experienceId
      ? await api("/experiences/" + experienceId + "/edit", scope())
      : await api("/drafts", {scope: scope(), mode: "manual"});
    setDraft(draft);
    state.error = "";
    if ($("experience-dialog").open) $("experience-dialog").close();
    location.hash = "interview";
  } catch (error) {
    alertToast(error.message);
  } finally {
    state.waiting = false;
    contextEnabled(true);
    render();
  }
}

function quoteControls(key, saved) {
  const slots = [...(saved ?? [])];
  if (slots.length < 4) slots.push({});
  return `<div><label>${fields[key]}</label>${slots.map((ref, index) => `
    <div class="reference-row"><input type="number" min="1" max="80" aria-label="${fields[key]}依据序号 ${index + 1}"
      data-turn="${key}" placeholder="序号" value="${escapeHTML(ref.turn)}">
      <input type="text" maxlength="1800" aria-label="${fields[key]}原文 ${index + 1}" data-quote="${key}" placeholder="逐字引用"
      value="${escapeHTML(ref.quote)}"></div>`).join("")}</div>`;
}

function transcriptView(turns, simulated = false) {
  return turns.length ? `<div class="quotes">${turns.map((turn, index) => `
    <div class="quote-line"><strong>#${index + 1} · ${simulated ? "模拟资料" : transcriptRoles[turn.role]}</strong>${escapeHTML(turn.text)}</div>`).join("")}</div>` :
    '<p class="help">暂无对话记录。手工录入会保留本次填写的内容作为人工来源。</p>';
}

function renderEditor() {
  const draft = state.draft;
  const item = draft.experience ?? {};
  const isAI = draft.provenance === "ai";
  const price = item.category === "价格促销";
  $("content").innerHTML = `
    <div class="section-head"><div><h2>${draft.base_version ? "更新经验" : "确认经验卡片"}</h2>
    <p>${isAI ? "AI 已完成结构化草稿。请逐项核对内容和店长原文。" : "由店长填写具体做法，也可补充形成经验的原始记录。"}
    保存后状态为待验证。</p></div><span class="pill ${isAI ? "good" : ""}">${isAI ? "AI 提取草稿" : "人工整理"}</span></div>
    ${draft.issues.length ? '<div class="banner error" role="alert"><strong>以下字段需复核后确认</strong><ul>' +
      draft.issues.map(issue => "<li>" + escapeHTML(issue) + "</li>").join("") + "</ul></div>" : ""}
    <form id="experience-form">
      <div class="fields">
        <label>经验标题 <input name="title" required minlength="2" maxlength="100" value="${escapeHTML(item.title)}" placeholder="例如：潮湿天气的轻薄通勤搭配"></label>
        <label>经验类型 <select name="category" required>${options([["", "选择类型"], ...categories.map(value => [value, value])], item.category)}</select></label>
        <label>商品或品类 <input name="product" maxlength="150" value="${escapeHTML(item.product)}" placeholder="未知可留空"></label>
        <label>适用场景 <input name="scenario" maxlength="600" value="${escapeHTML(item.scenario)}" placeholder="季节、客流或经营环境"></label>
        <label class="wide">触发条件 <textarea name="trigger" maxlength="600" placeholder="什么情况下采取行动？">${escapeHTML(item.trigger)}</textarea></label>
        <label class="wide">经营动作 <textarea name="action" required minlength="2" maxlength="800" placeholder="请填写具体的经营做法">${escapeHTML(item.action)}</textarea></label>
        <label data-price ${price ? "" : "hidden"}>折扣比例（%） <input name="discount_pct" type="number" min="0.01" max="99.99" step="0.01" value="${escapeHTML(item.discount_pct)}" placeholder="九折填写 90"></label>
        <label data-price ${price ? "" : "hidden"}>直接降价金额（元） <input name="markdown_amount" type="number" min="0.01" max="1000000" step="0.01" value="${escapeHTML(item.markdown_amount)}" placeholder="按实际情况填写"></label>
        <label data-price ${price ? "" : "hidden"}>策略类型
          <select name="strategy_type">${options([["", "请选择策略类型"], ...Object.entries(strategyLabels)])}</select>
          ${isAI ? '<span>AI 建议：' + escapeHTML(strategyLabels[item.strategy_type] || "不确定") + '</span>' : ""}
        </label>
        <label data-price ${price ? "" : "hidden"}>策略执行状态
          <select name="execution_status">${options([["", "请选择执行状态"], ...Object.entries(executionLabels)])}</select>
          ${isAI ? '<span>AI 建议：' + escapeHTML(executionLabels[item.execution_status] || "不确定") + '。请店长确认。</span>' : ""}
        </label>
        <label>限制条件 <textarea name="limitations" maxlength="600" placeholder="不适用的情况">${escapeHTML(item.limitations)}</textarea></label>
        <label>店长反馈的经营结果 <textarea name="outcome" maxlength="800" placeholder="可记录主观反馈">${escapeHTML(item.outcome)}</textarea></label>
      </div>
      ${enterpriseUI.editor(item.business_context, draft)}
      <p id="price-help" class="help" hidden>价格参数须与经营动作一致，可留空。仅已执行且当前适用的单件折扣或单件直接降价可推演。</p>
      <p id="missing-fields" class="help"></p>
      <details><summary>查看原始对话和已有依据</summary>${transcriptView(draft.transcript)}</details>
      <details id="evidence-details" ${draft.issues.length ? "open" : ""}><summary>编辑字段原文依据</summary>
        <p class="help">填入消息序号和逐字原文。补充依据的序号为 #${draft.transcript.length + 1}。</p>
        <div class="evidence-editor">${Object.keys(fields).map(key => quoteControls(key, item.evidence?.[key])).join("")}</div>
      </details>
      <label class="note-label">店长补充依据（可选）<textarea name="note" maxlength="1800" placeholder="如需修正、补充事实，可记录店长原话或现场记录。"></textarea></label>
      <label class="confirmation"><input type="checkbox" name="confirmed" required>我以店长身份确认已核对本条经验及依据，经营效果仍待验证。</label>
      <p class="banner error" id="editor-error" role="alert" hidden></p>
      <div class="actions"><button type="button" id="cancel-draft" class="button secondary">取消保存</button>
        <button type="submit" class="button" id="confirm-draft">${draft.base_version ? "确认并更新" : "确认入库"}</button></div>
    </form>`;
  const form = $("experience-form");
  const updateUnknowns = () => {
    const isPrice = form.elements.category.value === "价格促销";
    $("price-help").hidden = !isPrice;
    form.querySelectorAll("[data-price]").forEach(row => {
      row.hidden = !isPrice;
      row.querySelector("input, select").disabled = !isPrice;
    });
    form.elements.execution_status.required = isPrice;
    form.elements.strategy_type.required = isPrice;
    const missing = Object.keys(fields).filter(key => !["title", "category", "action"].includes(key)
      && (!priceKeys.includes(key) || isPrice) && !form.elements[key].value.trim());
    $("missing-fields").textContent = missing.length ? "未知项：" + missing.map(key => fields[key]).join("、") : "已填写全部适用字段。";
  };
  form.addEventListener("input", updateUnknowns);
  updateUnknowns();
  enterpriseUI.linkEditor(form);
  form.addEventListener("submit", event => { event.preventDefault(); void saveExperience(form); });
  $("cancel-draft").onclick = () => void draftAction("cancel");
}

function simpleActionPrice(action) {
  // 表单提前拦截直接的一句话冲突。上下文、否定和多段价格由后端统一判断。
  const clause = (action ?? "").normalize("NFKC").trim().replace(/[。!?]$/, "");
  if (/[,。;!?\r\n]/.test(clause)) return null;
  const discount = clause.match(/(?:打|按)(?:了)?\s*([一二三四五六七八九]{1,2}|[1-9](?:\.\d{1,2})?)\s*折$/);
  if (discount) {
    const digits = "零一二三四五六七八九";
    const raw = discount[1];
    const value = /^\d/.test(raw) ? Math.round(Number(raw) * 1000) / 100 :
      raw.length === 1 ? digits.indexOf(raw) * 10 : digits.indexOf(raw[0]) * 10 + digits.indexOf(raw[1]);
    return {field: "discount_pct", value};
  }
  const amount = clause.match(/(?:直接降价|降价|直降|每件减)(?:了)?\s*(\d+(?:\.\d{1,2})?)\s*(?:元|块)$/);
  return amount ? {field: "markdown_amount", value: Number(amount[1])} : null;
}

async function saveExperience(form) {
  if (state.waiting) return;
  const item = {evidence: {}};
  try {
    for (const key of Object.keys(fields)) {
      const input = form.elements[key];
      const value = input.disabled ? "" : input.value.trim();
      item[key] = value ? (priceKeys.includes(key) ? Number(value) : value) : null;
      if (input.disabled) continue;
      const turns = [...form.querySelectorAll(`[data-turn="${key}"]`)];
      const texts = [...form.querySelectorAll(`[data-quote="${key}"]`)];
      const evidence = [];
      turns.forEach((node, index) => {
        const quote = texts[index].value.trim();
        if (!node.value && !quote) return;
        if (!node.value || !quote) throw new Error(fields[key] + "的原文依据需同时填写序号与引文。");
        evidence.push({turn: Number(node.value), quote});
      });
      const previous = state.draft.experience;
      const inherited = JSON.stringify(evidence) === JSON.stringify(previous?.evidence?.[key] ?? []);
      if (evidence.length && !(state.draft.provenance === "manual" && inherited && item[key] !== previous?.[key])) {
        item.evidence[key] = evidence;
      }
    }
    item.execution_status = item.category === "价格促销" ? form.elements.execution_status.value || null : null;
    item.strategy_type = item.category === "价格促销" ? form.elements.strategy_type.value || null : null;
    if (item.discount_pct !== null && item.markdown_amount !== null) {
      throw new Error("价格策略只能二选一，请保留折扣比例或直接降价金额中的一项。");
    }
    const actionPrice = simpleActionPrice(item.action);
    const priceField = priceKeys.find(key => item[key] !== null);
    if (priceField && actionPrice && (actionPrice.field !== priceField || actionPrice.value !== item[priceField])) {
      throw new Error("经营动作中的价格与「" + fields[priceField] + "」不一致，请核对后修改。");
    }
    item.business_context = enterpriseUI.contextPayload(form);
    enterpriseUI.stopHistoryPreview();
    state.waiting = true;
    contextEnabled(false);
    $("confirm-draft").disabled = true;
    $("cancel-draft").disabled = true;
    $("editor-error").hidden = true;
    const saved = await api(draftPath("confirm"), {
      ...draftRequest(), confirmed: true, experience: item, note: form.elements.note.value.trim() || null,
      allow_share: form.elements.allow_share.checked,
      link_history: form.elements.link_history.disabled ? null : form.elements.link_history.checked,
    });
    setDraft(null);
    alertToast("已保存 · " + saved.experience.title + " " + saved.id);
    state.filters = {q: "", store: "", category: ""};
    location.hash = "library";
    await refreshProgress();
    await showDetail(saved.id);
  } catch (error) {
    if (form.isConnected) {
      $("editor-error").hidden = false;
      $("editor-error").textContent = error.message;
    } else alertToast(error.message);
  } finally {
    state.waiting = false;
    contextEnabled(true);
    if (form.isConnected) {
      $("confirm-draft").disabled = false;
      $("cancel-draft").disabled = false;
      enterpriseUI.resumeHistoryPreview(form);
    } else $("top-manual").disabled = Boolean(state.draft);
  }
}

function renderLibrary() {
  const filters = state.filters;
  $("content").innerHTML = `
    <div class="section-head"><div><h2>${escapeHTML(state.region.name)}经验库</h2><p>查看区域内已由店长确认的经验及历史版本。</p></div></div>
    <form id="filters" class="filters">
      <label>关键词 <input name="q" type="search" maxlength="100" placeholder="搜索标题、商品或经营动作" value="${escapeHTML(filters.q)}"></label>
      <label>门店 <select name="store">${options([["", "全部门店"], ...state.region.stores.map(item => [item.id, item.name])], filters.store)}</select></label>
      <label>经验类型 <select name="category">${options([["", "全部类型"], ...categories.map(item => [item, item])], filters.category)}</select></label>
      <button type="submit" class="button secondary">查询</button>
    </form>
    <div id="records"><p class="empty">正在加载经验…</p></div>
    ${enterpriseUI.sharedPanel()}`;
  enterpriseUI.bindSharing();
  $("filters").onsubmit = event => {
    event.preventDefault();
    state.filters = Object.fromEntries(new FormData(event.target));
    void loadRecords();
  };
  void loadRecords();
}

async function loadRecords() {
  const request = ++state.listRequest;
  const generation = state.generation;
  const records = $("records");
  records.innerHTML = '<p class="empty">正在加载经验…</p>';
  try {
    const selected = Object.entries(state.filters).filter(([, value]) => value.trim());
    const list = await api(regionPath() + "/experiences?" + new URLSearchParams(selected).toString());
    if (request !== state.listRequest || generation !== state.generation || !records.isConnected) return;
    if (!list.length) {
      records.innerHTML = '<p class="empty">没有符合条件的已确认经验。</p>';
      return;
    }
    records.innerHTML = `<div class="record-list">${list.map(item => `<article class="record">
      <div><div class="tags"><span class="pill">${escapeHTML(item.category)}</span>
        ${item.is_demo ? '<span class="pill">模拟数据</span>' : ""}
        ${item.supports_simulation ? '<span class="pill good">可推演</span>' : ""}</div>
        <h3>${escapeHTML(item.title)}</h3><p>${escapeHTML(item.action)}</p>
        <p class="meta">${escapeHTML(item.store_name)} · ${escapeHTML(item.manager_name)} · V${item.version} · ${escapeHTML(item.verification)}</p>
      </div><button class="button secondary" type="button" data-detail="${escapeHTML(item.id)}">查看详情</button></article>`).join("")}</div>`;
    records.querySelectorAll("[data-detail]").forEach(button => {
      button.onclick = () => void showDetail(button.dataset.detail);
    });
  } catch (error) {
    if (request === state.listRequest && records.isConnected) {
      records.innerHTML = '<p class="banner error" role="alert">' + escapeHTML(error.message) + "</p>";
    }
  }
}

function readableDate(isoString) {
  return new Intl.DateTimeFormat("zh-CN", {dateStyle: "medium", timeStyle: "short"}).format(new Date(isoString));
}

async function showDetail(id, version) {
  const request = ++state.detailRequest;
  try {
    const record = await api(regionPath() + "/experiences/" + encodeURIComponent(id) + (version ? "?version=" + version : ""));
    if (request !== state.detailRequest) return;
    const item = record.experience;
    const canEdit = manager() && record.store_id === scope().store_id && record.version === record.current_version;
    const missing = record.missing_fields;
    const evidence = Object.entries(item.evidence).flatMap(([key, list]) => list.map(ref =>
      `<div class="quote-line"><strong>${fields[key]} · #${ref.turn}</strong>${escapeHTML(ref.quote)}</div>`)).join("");
    $("dialog-content").innerHTML = `
      <div class="section-head"><div><div class="tags"><span class="pill">${escapeHTML(record.verification)}</span>
      ${record.is_demo ? '<span class="pill">模拟数据</span>' : ""}
      ${record.supports_simulation ? '<span class="pill good">可推演</span>' : ""}</div>
      <h2 id="detail-title">${escapeHTML(item.title)}</h2>
      <p>${escapeHTML(record.id)} · V${record.version} · ${escapeHTML(record.region_name)} · ${escapeHTML(record.store_name)} · ${escapeHTML(record.manager_name)}</p>
      <p>创建 ${readableDate(record.created_at)} · 本版更新 ${readableDate(record.updated_at)} · ${{ai: "AI 提取，经店长确认", manual: "店长人工录入", demo: "模拟经营经验"}[record.provenance]}</p>
      </div><button id="close-detail" type="button" class="button quiet" aria-label="关闭经验详情">关闭</button></div>
      <dl class="detail-values">${item.category === "价格促销" ?
        '<div><dt>策略执行状态</dt><dd>' + escapeHTML(executionLabels[item.execution_status] || "旧版本未确认") + '</dd></div>' +
        '<div><dt>策略类型</dt><dd>' + escapeHTML(strategyLabels[item.strategy_type] || "需重新确认") + '</dd></div>' : ""}${
        Object.keys(fields).filter(key => key !== "title").map(key =>
        `<div><dt>${fields[key]}</dt><dd>${escapeHTML(priceKeys.includes(key) && item.category !== "价格促销" ? "不适用" : displayValue(key, item[key]))}</dd></div>`).join("")}</dl>
      ${record.simulation_reason ? '<p class="help">推演资格：' + escapeHTML(record.simulation_reason) + '</p>' : ""}
      ${enterpriseUI.detail(record)}
      ${pilotUI.reliability(record.reliability)}
      <p class="help" id="detail-missing">${missing.length ? "未知项：" + missing.map(key => fields[key]).join("、") : "已填写全部适用字段。"}</p>
      <details ${version ? "open" : ""}><summary>历史版本（${record.versions.length}）</summary><div class="history">
      ${record.versions.map(item => `<button type="button" class="button secondary" data-version="${item.version}" ${item.version === record.version ? "disabled" : ""}>V${item.version}${item.version === record.current_version ? " · 当前" : ""}</button>`).join("")}
      </div></details>
      <details><summary>关键字段原文依据</summary><div class="quotes">${evidence || "暂无原文引文。"}</div></details>
      <details><summary>原始对话与来源记录</summary>${transcriptView(record.transcript, record.provenance === "demo")}</details>
      ${canEdit ? '<div class="actions"><span></span><button type="button" class="button" id="edit-experience">更新经验</button></div>' : ""}`;
    if (!$("experience-dialog").open) $("experience-dialog").showModal();
    $("close-detail").onclick = () => $("experience-dialog").close();
    $("dialog-content").querySelectorAll("[data-version]").forEach(button => {
      button.onclick = () => void showDetail(id, Number(button.dataset.version));
    });
    if ($("edit-experience")) $("edit-experience").onclick = () => void newManual(id);
  } catch (error) {
    if (request === state.detailRequest) alertToast(error.message);
  }
}

async function init() {
  try {
    [state.config, state.products] = await Promise.all([api("/config"), api("/products")]);
    $("region").innerHTML = options(state.config.regions.map(item => [item.id, item.name]));
    state.region = state.config.regions[0];
    putStores();
    $("region").onchange = () => {
      state.region = state.config.regions.find(item => item.id === $("region").value);
      putStores();
      void reloadContext();
    };
    $("store").onchange = () => void reloadContext();
    $("role").onchange = () => void reloadContext();
    $("top-manual").onclick = () => void newManual();
    window.addEventListener("hashchange", render);
    $("experience-dialog").addEventListener("close", () => { state.detailRequest += 1; });
    await reloadContext();
  } catch (error) {
    $("content").innerHTML = '<p class="banner error" role="alert">启动工作区失败。请确认服务已启动后刷新页面。</p>';
  }
}

document.addEventListener("DOMContentLoaded", init, {once:true});

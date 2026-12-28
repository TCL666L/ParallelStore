
"use strict";

const pilotUI = (() => {
  const h = escapeHTML;
  const base = "/verified-pilots";
  const status = {registered:"已登记",in_progress:"进行中",awaiting_validation:"待验证",pending_review:"待人工复核",
    effective:"有效",ineffective:"无效",insufficient:"证据不足"};
  const adoptionStatus = {unproven:"未找到事前采用凭据，仅记录参考结果。",pending:"现有活动或经营证据不足以完成归属。",
    conflict:"该活动已有归属记录。",confirmed:"事前采用与实际活动已核对。"};
  const goals = {profit:"提高毛利润",inventory:"消化库存",revenue:"提高销售额",traffic:"增加客流"};
  const n = value => value == null ? "—" : Number(value).toLocaleString("zh-CN",{maximumFractionDigits:2});
  const money = cents => cents == null ? "—" : "¥"+Number(cents/100).toLocaleString("zh-CN",{minimumFractionDigits:2,maximumFractionDigits:2});
  const rate = value => value == null ? "暂无验证" : n(value*100)+"%";
  const priceLabel = policy => policy?.strategy_type==="unit_discount" ? "实付 "+n(policy.discount_pct)+"%" :
    policy?.strategy_type==="unit_markdown" ? "每件直降 "+money(policy.markdown_amount*100) : "";
  const paired = ["treated_pre","treated_during","control_pre","control_during"];
  const group = ["试点前","试点期间","对照前","对照期间"];
  const sourceName = kind => kind==="synthetic" ? "合成演示" : "经营记录";

  function reliability(data, compact=false) {
    if (!data) return "";
    const summary = "跨店试点 "+data.cross_store_trials+" 次 · 有效 "+data.effective+" 次 · 有效率 "+rate(data.success_rate);
    if (compact) return summary;
    return `<details class="pilot-reliability"><summary>经验可靠性 · ${h(summary)}</summary>
      ${Object.entries(data.by_source || {}).map(([kind,row])=>`<p>${sourceName(kind)} · ${row.cross_store_trials} 次 ·
        有效 ${row.effective} 次 · 有效率 ${rate(row.success_rate)} · 参考净增量 ${money(row.net_cents)}</p>`).join("")}
      <p>无效 ${data.ineffective} 次 · 证据不足 ${data.insufficient} 次 · 归属未核实 ${data.unattributed || 0} 次</p>
      <p>有效贡献参考净增量 ${money(data.net_cents)} · 无效试点观察净增量 ${money(data.ineffective_net_cents)}</p>
      <p>已验证区域 ${h(data.regions.join("、") || "暂无")} · 门店 ${h(data.stores.join("、") || "暂无")}
      ${data.latest ? " · 最近复核 "+h(data.latest.slice(0,10)) : ""}</p>
      ${data.cases.length ? "<ul>"+data.cases.map(x=>`<li>${h(x.region)} · ${h(x.store)} · ${status[x.state]}${x.adoption_verified ? "" : " · 归属未核实"} · ${sourceName(x.data_source)}
          ${x.net_cents==null ? "" : " · "+money(x.net_cents)}</li>`).join("")+"</ul>" : '<p class="help">当前版本暂无已复核案例。</p>'}
      </details>`;
  }

  function modal(title) {
    document.querySelector("#verified-pilot-dialog")?.close();
    const dialog = document.createElement("dialog");
    dialog.id = "verified-pilot-dialog";
    dialog.className = "pilot-modal";
    dialog.innerHTML = `<div class="section-head"><h2>${h(title)}</h2><button type="button" class="button quiet" data-close>关闭</button></div>
      <div class="pilot-dialog-body"><p class="help">正在读取…</p></div>`;
    dialog.addEventListener("close",()=>dialog.remove());
    dialog.querySelector("[data-close]").onclick=()=>dialog.close();
    document.body.append(dialog);
    dialog.showModal();
    return dialog;
  }

  async function openRegistration(source) {
    if (manager()) return;
    const generation=state.generation;
    const actor=scope();
    const dialog=modal("登记验证试点");
    const body=dialog.querySelector(".pilot-dialog-body");
    const current=()=>dialog.isConnected && dialog.open && generation===state.generation;
    try {
      const data=await api(base+"/options",{scope:actor,source});
      if (!current()) return;
      body.innerHTML=`<p>${h(data.product)} · ${h(data.sku)} · ${h(data.experience_id)} V${data.version} · 贡献人 ${h(data.contributor)}</p>
        <p class="help">${h(goals[data.goal])} · ${h(data.policy.title)} · ${h(priceLabel(data.policy))} · 执行结果将读取经营台账。</p>
        <form id="verified-register-form">
          <div class="pilot-grid">
            <label>试点开始<input name="start" type="date" required min="${h(data.earliest || "2000-01-01")}" value="${h(data.today)}"></label>
            <label>试点结束<input name="end" type="date" required value="${h(data.today)}"></label>
            <label>对照门店<select name="control_id" required></select></label>
            <label>已知额外成本（元）<input name="extra_cost" type="number" min="0" step=".01" placeholder="留空按台账取值"></label>
          </div>
          <p class="pilot-control-basis help"></p>
          <label>人工补充说明<textarea name="note" maxlength="500" rows="2"></textarea></label>
          <p class="pilot-action-status" aria-live="polite"></p>
          <button type="submit" class="button">确认登记</button>
        </form>`;
      const form=body.querySelector("form");
      const selection=form.elements.control_id;
      let controls=data.controls,serial=0;
      const guide=()=>{ const chosen=controls.find(row=>row.id===selection.value);
        body.querySelector(".pilot-control-basis").textContent=chosen ?
          (chosen.score==null ? "" : "相似度 "+n(chosen.score)+" · ")+chosen.basis : ""; };
      function setControls(){
        selection.innerHTML=options(controls.map(row=>[row.id,row.name+" · "+row.city+(row.score==null ? "" : " · "+n(row.score))]));
        guide();
      }
      setControls();
      selection.onchange=guide;
      form.elements.start.onchange=async()=>{
        const token=++serial;
        if (!form.elements.start.value) return;
        if (form.elements.end.value<form.elements.start.value) form.elements.end.value=form.elements.start.value;
        selection.disabled=true;
        try {
          const adjusted=await api(base+"/options",{scope:actor,source,start:form.elements.start.value});
          if (!current() || token!==serial) return;
          controls=adjusted.controls;
          setControls();
        } catch (error) { if (current() && token===serial) body.querySelector(".pilot-control-basis").textContent=error.message; }
        finally { if (current() && token===serial) selection.disabled=false; }
      };
      form.onsubmit=async event=>{
        event.preventDefault();
        if (!current() || selection.disabled) return;
        const values=Object.fromEntries(new FormData(form));
        values.extra_cost=values.extra_cost || null;
        event.submitter.disabled=true;
        const live=body.querySelector(".pilot-action-status");
        try {
          const trial=await api(base,{scope:actor,source,...values});
          if (!current()) return;
          dialog.close();
          alertToast("已登记验证试点 "+trial.id);
          location.hash="#contribution";
        } catch (error) { if(current()) live.textContent=error.message; }
        finally { event.submitter.disabled=false; }
      };
    } catch (error) { if(current()) body.textContent=error.message; }
  }

  const entry = (run, manualRow=null, target=null) => {
    if (manager()) return "";
    if (manualRow) return manualRow.source?.exploration_risk ? "" :
      `<button type="button" class="button secondary" data-pilot-run="${h(run.id)}"
        data-pilot-kind="manual" data-pilot-strategy="${h(manualRow.key)}" data-pilot-target="${h(target)}">登记验证试点</button>`;
    if (run.decision!=="trial") return "";
    return `<button type="button" class="button secondary" data-pilot-run="${h(run.id)}" ${run.saved_at ? "" : "disabled title='请先保存智能推演'"}>登记试点</button>`;
  };

  function bindEntry(root) {
    for (const button of root.querySelectorAll("[data-pilot-run]")) {
      button.onclick=()=>void openRegistration({kind:button.dataset.pilotKind || "smart",run_id:button.dataset.pilotRun,
        target_store:button.dataset.pilotTarget || null,strategy_key:button.dataset.pilotStrategy || null});
    }
  }

  function evidence(data) {
    if (!data) return '<p class="help">结束后可读取两店经营数据并生成效果验证。</p>';
    const ef=data.effect;
    const observations=data.observations || {};
    return `<div class="pilot-evidence">
      <p>${data.evidence==="ready" ? "经营证据通过核对" : "证据不足"} · ${h(data.sample_method || "")}
      · 截止 ${h(data.as_of)} · ${h(data.activity || "未识别执行活动")}</p>
      ${data.issues.map(t=>`<p class="help">${h(t)}</p>`).join("")}
      ${data.coverage_note ? `<p class="help">${h(data.coverage_note)}</p>` : ""}
      ${data.attribution ? `<p class="help">${h(adoptionStatus[data.attribution])}</p>` : ""}
      <p>前期匹配 ${data.pre_days?.length || 0} 天 · 试点匹配 ${data.trial_days?.length || 0} / ${data.expected_days || 0} 天</p>
      ${ef ? `<div class="pilot-metrics">
        <span>增量净销量 <strong>${n(ef.incremental_units)} 件</strong></span>
        <span>增量销售额 <strong>${money(ef.incremental_revenue_cents)}</strong></span>
        <span>增量商品毛利润 <strong>${money(ef.incremental_gross_cents)}</strong></span>
        <span>参考净增量 <strong>${money(ef.net_cents)}</strong></span>
        <span>营销成本 <strong>${money(ef.extra_cents)}</strong></span>
        <span>参考客流增量 <strong>${n(ef.incremental_footfall)}</strong></span></div>
        <p class="help">${h(data.cost_source)} · ${data.goal_met ? "达到登记经营目标" : "暂未认定达到登记目标"}。依据是同期观察。</p>` : ""}
      <details><summary>经营数据及计算依据</summary>
        <div class="pilot-table-scroll"><table><thead><tr><th>区间</th><th>样本</th><th>净销量</th><th>销售额</th><th>毛利润</th><th>期初 ／ 期末</th><th>退货</th></tr></thead>
          <tbody>${paired.flatMap((key,i)=>{const row=observations[key]; return row ? [`<tr><th>${group[i]}</th><td>${n(row.days)}</td>
          <td>${n(row.units)}</td><td>${money(row.revenue_cents)}</td><td>${money(row.gross_cents)}</td><td>${n(row.opening)} ／ ${n(row.closing)}</td><td>${n(row.returns)}</td></tr>`] : [];}).join("")}
          </tbody></table></div>
        <p>${h(data.method)}。参考利润按试点前期单位毛利润计算；实际金额按成交价与成本计算，均使用扣除退货的净销量。</p>
        ${ef ? `<p>日均销量 T0 / T1 / C0 / C1：${ef.means.map(n).join(" / ")}。参考销量 ${n(ef.reference_units)}，对照自然变化比例 ${n(ef.natural_ratio)}。</p>` : ""}
        <p>活动日期 ${h((data.trial_days || []).join("、"))}</p><p>前期日期 ${h((data.pre_days || []).join("、"))}</p>
        ${(data.excluded || []).map(row=>`<p class="help">排除 ${h(row.day)} · ${h(row.reason)}</p>`).join("")}
      </details></div>`;
  }

  function trial(t){
    const full=t.validation!==undefined;
    const verify=full && !manager() && !t.nominated_at &&
      ["awaiting_validation","pending_review","effective","ineffective","insufficient"].includes(t.status);
    const review=full && !manager() && t.status==="pending_review";
    return `<article class="trial-card" data-verified-trial="${h(t.id)}">
      <div class="surface-head"><div><h3>${h(t.target_name)} · ${h(t.product_name)}</h3>
      <p>${h(t.experience_id)} V${t.version} · ${h(t.source_name)} · ${h(t.contributor_name)} · ${h(goals[t.goal])}</p></div>
      <span class="pill ${t.status==="effective"?"good":""}">${status[t.status]}${t.reviewed_at && !t.adoption_verified ? " · 归属未核实" : ""} · ${sourceName(t.data_source)}</span></div>
      <p>${h(t.start)} 至 ${h(t.end)}${t.control_name ? " · 对照 "+h(t.control_name) : ""}
      ${t.policy ? " · "+h(priceLabel(t.policy)) : ""}</p>
      ${t.origin_region===scope().region ? '<button type="button" class="button quiet" data-pilot-experience>查看经验版本</button>' : ""}
      ${t.smart_id || t.simulation_id ? `<button type="button" class="button quiet" data-open-pilot-run>查看原推演 · ${h(t.smart_id || t.simulation_id)}</button>` : ""}
      ${t.validation !== undefined ? evidence(t.validation) : `<p>经复核参考净增量 ${money(t.reference_net_cents)}</p>`}
      ${t.note && !t.reviewed_at ? `<p class="help">人工说明 · ${h(t.note)}</p>` : ""}
      ${t.review_note ? `<p>复核理由 · ${h(t.review_note)} · ${h(t.reviewed_by)} · ${h(t.reviewed_at.slice(0,10))}</p>` : ""}
      ${t.nomination ? `<p>已提名${t.data_source==="synthetic"?"模拟奖励":""} ${money(t.nomination.amount_cents)}
          · 依据 ${money(t.nomination.basis_cents)} · ${h(t.nomination.by)} · ${h(t.nomination.at.slice(0,10))}</p>` :
          t.suggested_cents ? `<p>建议${t.data_source==="synthetic"?"模拟":""}奖励 ${money(t.suggested_cents)}</p>` : ""}
      ${t.review_history?.length ? `<details><summary>过往验证和复核记录</summary><ul>${t.review_history.map(r=>`<li>
        ${h(r.archived_at)} · ${h(status[r.prior_state] || "待复核")} · ${h(r.prior_reviewed_by || "—")}
        ${r.prior_review_note ? " · "+h(r.prior_review_note) : ""}</li>`).join("")}</ul></details>` :
        t.history_count ? `<button type="button" class="button quiet" data-pilot-detail="${h(t.id)}">查看过往复核（${t.history_count}）</button>` : ""}
      ${verify ? `<button type="button" class="button secondary" data-pilot-verify>${t.validation ? "重新验证经营效果" : "验证经营效果"}</button>` : ""}
      ${review ? `<form class="pilot-review-v5"><label>复核结果<select name="state" required>${options([["","选择结果"],["effective","有效"],["ineffective","无效"],["insufficient","证据不足"]])}</select></label>
        <label>复核理由<input name="note" required minlength="2" maxlength="500"></label><button class="button" type="submit">确认复核</button></form>` : ""}
      ${!manager() && t.suggested_cents && !t.nominated_at && t.validation!==undefined ? '<button class="button" type="button" data-pilot-nominate>提名模拟奖励</button>' : ""}
      ${t.validation!==undefined && !t.reviewed_at ? `<details><summary>补充人工说明</summary><form class="pilot-memo-v5">
        <label>说明<textarea name="note" maxlength="500">${h(t.note || "")}</textarea></label><button type="submit" class="button secondary">保存说明</button>
        </form></details>` : ""}
      </article>`;
  }

  async function mount(root) {
    const gen=state.generation;
    const actor=scope();
    const current=()=>gen===state.generation && root.isConnected && page()==="contribution";
    root.innerHTML=`<section class="surface"><div class="surface-head"><div><h2>贡献概览</h2>
      <p>只有经复核的实际试点可形成贡献。合成演示与经营记录分别统计。</p></div></div>
      <form class="pilot-filter"><label>门店<select name="store">${options([["","全部"],...state.region.stores.map(s=>[s.id,s.name])])}</select></label>
      <label>试点开始日从<input type="date" name="start"></label><label>至<input type="date" name="end"></label>
      <button class="button secondary" type="submit">筛选</button></form><div class="pilot-panel"></div></section>`;
    const form=root.querySelector("form");
    const panel=root.querySelector(".pilot-panel");
    let seq=0;
    async function load(){
      const token=++seq;
      const filter=Object.fromEntries(new FormData(form));
      try{
        const data=await api(base+"/overview",{scope:actor,...Object.fromEntries(Object.entries(filter).map(([key,value])=>[key,value||null]))});
        if(!current() || token!==seq) return;
        const total=data.totals.synthetic;
        const real=data.totals.operational;
        function metrics(value) {
          return [["跨店采用",value.adopted],["完成试点",value.completed],
            ["有效／无效",value.effective+" ／ "+value.ineffective],["有效率",rate(value.success_rate)],
            ["有效贡献净增量",money(value.net_cents)],["无效试点观察净增量",money(value.ineffective_net_cents)],
            ["归属未核实",value.unattributed],["建议奖励",money(value.reward_cents)]]
            .map(([label,count])=>`<span>${label}<strong>${count}</strong></span>`).join("");
        }
        panel.innerHTML=`<h3>合成演示 · 已授权分享 ${data.totals.shared} 条</h3>
          <div class="pilot-metrics">${metrics(total)}</div>
          ${real.completed || real.adopted ? `<h3>经营记录</h3><div class="pilot-metrics">${metrics(real)}</div>` : ""}
          <p class="help">演示奖励按正向参考净增量的 ${n(data.reward_rule.basis_points/100)}%，单次上限 ${money(data.reward_rule.cap_cents)}。</p>
          <h3>店长贡献排行</h3>
          ${data.rankings.map(r=>`<details class="pilot-ranking"><summary>${h(r.manager_name)} · ${h(r.name)} · ${sourceName(r.data_source)}
          · 贡献 ${r.total} 条 · 跨店采用 ${r.adopted} 次 · 有效 ${r.effective} 次 · ${rate(r.success_rate)}
          · 有效贡献净增量 ${money(r.net_cents)} · 建议奖励 ${money(r.reward_cents)}</summary>
          ${r.trials.map(t=>`<p><button type="button" class="button quiet" data-pilot-detail="${h(t.id)}">${h(t.experience_id)} V${t.version}
          · ${h(t.target_name)} · ${status[t.status]}</button></p>`).join("") || '<p class="help">暂无验证试点。</p>'}</details>`).join("")}
          <h3>试点与奖励管理</h3><p class="pilot-action-status" aria-live="polite"></p>
          ${data.trials.length ? data.trials.map(trial).join("") : '<p class="help">暂无验证试点。请从已保存的推演登记。</p>'}`;
        bind(panel,data.trials);
      } catch(error) { if(current() && token===seq) panel.textContent=error.message; }
    }

    function bind(area,rows) {
      async function action(button,path,body){
        button.disabled=true;
        try{
          await api(base+"/"+path,body);
          if (current()) await load();
        } catch(error) {
          const statusNode=area.querySelector(".pilot-action-status") || panel.querySelector(".pilot-action-status");
          if (current() && statusNode) statusNode.textContent=error.message;
        } finally {button.disabled=false;}
      }
      for (const card of area.querySelectorAll("[data-verified-trial]")){
        const id=card.dataset.verifiedTrial;
        for (const [key,end] of [["verify","verify"],["nominate","nominate"]]){
          const button=card.querySelector("[data-pilot-"+key+"]");
          if(button) button.onclick=()=>void action(button,id+"/"+end,actor);
        }
        const review=card.querySelector(".pilot-review-v5");
        if(review) review.onsubmit=event=>{event.preventDefault();void action(event.submitter,id+"/review",
          {scope:actor,decision:Object.fromEntries(new FormData(review))});};
        const memo=card.querySelector(".pilot-memo-v5");
        if(memo) memo.onsubmit=event=>{event.preventDefault();void action(event.submitter,id+"/memo",
          {scope:actor,note:memo.elements.note.value});};
        const experience=card.querySelector("[data-pilot-experience]");
        if(experience) experience.onclick=()=>{
          const item=rows.find(t=>t.id===id);
          document.querySelector("#verified-pilot-dialog")?.close();
          void showDetail(item.experience_id,item.version);
        };
        const original=card.querySelector("[data-open-pilot-run]");
        if(original) original.onclick=async()=>{
          const item=rows.find(t=>t.id===id);
          const dialog=modal("原推演快照");
          const content=dialog.querySelector(".pilot-dialog-body");
          try{
            const saved=item.smart_id ? await api("/smart/history",{scope:actor,target_store:item.store_id,run_id:item.smart_id}) :
              await api("/regions/"+actor.region+"/simulations/"+encodeURIComponent(item.simulation_id));
            if(!dialog.open || !current()) return;
            const scenarios=saved.projection?.scenarios || saved.result?.stores.map(s=>({label:s.key,metrics:s})) || [];
            content.innerHTML=`<p>${h(item.experience_id)} V${item.version} · ${h(item.target_name)} · ${h(saved.day || saved.created_at)}</p>
              <p class="help">历史模拟值仅用于追溯引用。</p>
              <ul>${scenarios.map(s=>`<li>${h(s.label)} · 销量 ${n(s.metrics.sales)} · 销售额 ${money(s.metrics.revenue*100)} · 商品毛利润 ${money(s.metrics.gross_profit*100)}</li>`).join("")}</ul>`;
          } catch(error){if(dialog.open) content.textContent=error.message;}
        };
      }
      for (const button of area.querySelectorAll("[data-pilot-detail]")){
        button.onclick=async()=>{
          const dialog=modal("经验采用与复核记录");
          const content=dialog.querySelector(".pilot-dialog-body");
          try{
            const result=await api(base+"/"+button.dataset.pilotDetail+"/detail",actor);
            if(!dialog.open || !current()) return;
            content.innerHTML=trial(result);
            bind(content,[result]);
          } catch(error){if(dialog.open) content.textContent=error.message;}
        };
      }
    }
    form.onsubmit=event=>{event.preventDefault();void load();};
    await load();
  }

  return {entry,bindEntry,reliability,mount};
})();

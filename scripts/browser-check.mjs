// 使用本机 Chromium 与 Node.js WebSocket。验收数据始终写入临时 SQLite。
import assert from "node:assert/strict";
import {spawn, spawnSync} from "node:child_process";
import {existsSync, mkdtempSync, mkdirSync, readdirSync, readFileSync, rmSync, writeFileSync} from "node:fs";
import {createServer} from "node:net";
import {tmpdir} from "node:os";
import {dirname, join, resolve} from "node:path";
import {setTimeout as delay} from "node:timers/promises";
import {fileURLToPath} from "node:url";

const root = dirname(dirname(fileURLToPath(import.meta.url)));
const args = process.argv.slice(2);
const live = args.includes("--live");
const businessLive = args.includes("--business-live");
const screenshotDirectory = args.find(arg => !arg.startsWith("--"));
const screenshots = screenshotDirectory ? resolve(screenshotDirectory) : null;
const temporary = mkdtempSync(join(tmpdir(), "parallelstore-browser-"));
const python = process.env.PARALLELSTORE_PYTHON || "python";
const env = {...process.env, PARALLELSTORE_DB: join(temporary, "acceptance.sqlite3"), PYTHONIOENCODING: "utf-8",
  PYTHONDONTWRITEBYTECODE: "1", PARALLELSTORE_LIVE_BUSINESS: businessLive ? "1" : "0",
  PARALLELSTORE_LIVE_INTERVIEW: live ? "1" : "0",
};

function chromePath() {
  const local = process.env.LOCALAPPDATA ?? "";
  const cache = join(local, "ms-playwright");
  const cached = existsSync(cache) ? readdirSync(cache).filter(name => /^chromium-\d+$/.test(name))
    .sort((left, right) => Number(right.split("-")[1]) - Number(left.split("-")[1]))
    .map(name => join(cache, name, "chrome-win64", "chrome.exe")) : [];
  return [process.env.CHROME_PATH, ...cached,
    join(process.env.ProgramFiles ?? "", "Google", "Chrome", "Application", "chrome.exe"),
    join(process.env["ProgramFiles(x86)"] ?? "", "Microsoft", "Edge", "Application", "msedge.exe"),
  ].find(path => path && existsSync(path));
}

async function until(predicate, label, ms = 12000) {
  const deadline = Date.now() + ms;
  while (Date.now() < deadline) {
    if (await predicate()) return;
    await delay(100);
  }
  throw new Error("Timed out: " + label);
}

async function freePort() {
  const listener = createServer();
  await new Promise((resolve, reject) => {
    listener.on("error", reject);
    listener.listen(0, "127.0.0.1", resolve);
  });
  const port = listener.address().port;
  await new Promise(resolve => listener.close(resolve));
  return port;
}

class BrowserConnection {
  constructor(url) {
    this.socket = new WebSocket(url);
    this.pending = new Map();
    this.errors = [];
    this.httpErrors = [];
    this.sequence = 0;
    this.ready = new Promise((resolve, reject) => {
      this.socket.addEventListener("open", resolve, {once: true});
      this.socket.addEventListener("error", reject, {once: true});
    });
    this.socket.addEventListener("message", event => {
      const data = JSON.parse(event.data);
      if (data.id) {
        const call = this.pending.get(data.id);
        if (!call) return;
        this.pending.delete(data.id);
        clearTimeout(call.timer);
        if (data.error) call.reject(new Error(data.error.message));
        else call.resolve(data.result);
      }
      if (data.method === "Runtime.exceptionThrown") this.errors.push(data.params.exceptionDetails.exception?.description ?? data.params.exceptionDetails.text);
      if (data.method === "Runtime.consoleAPICalled" && ["error", "assert"].includes(data.params.type)) {
        this.errors.push(data.params.args.map(item => item.value ?? item.description).join(" "));
      }
      if (data.method === "Log.entryAdded" && data.params.entry.level === "error") {
        const entry = data.params.entry;
        const expectedRejection = entry.source === "network" && entry.url?.endsWith("/confirm") && /\b422\b/.test(entry.text);
        if (!expectedRejection) this.errors.push(entry.text + (entry.url ? " (" + entry.url + ")" : ""));
      }
      if (data.method === "Network.loadingFailed" && !data.params.canceled) this.errors.push(data.params.errorText);
      if (data.method === "Network.responseReceived" && data.params.response.status >= 400) {
        this.httpErrors.push(data.params.response);
      }
    });
  }

  async send(method, params = {}) {
    await this.ready;
    return new Promise((resolve, reject) => {
      const id = ++this.sequence;
      const timer = setTimeout(() => { this.pending.delete(id); reject(new Error(method + " timed out")); }, 10000);
      this.pending.set(id, {resolve, reject, timer});
      this.socket.send(JSON.stringify({id, method, params}));
    });
  }

  async page(fn, ...args) {
    const expression = "(" + fn.toString() + ")(..." + JSON.stringify(args) + ")";
    const result = await this.send("Runtime.evaluate", {expression, awaitPromise: true, returnByValue: true});
    if (result.exceptionDetails) throw new Error(result.exceptionDetails.exception?.description);
    return result.result.value;
  }

  async click(selector) {
    await this.page(target => {
      const button = document.querySelector(target);
      if (!button || button.disabled || !button.getClientRects().length) throw new Error("Unavailable control " + target);
      button.click();
    }, selector);
  }

  async change(selector, value) {
    await this.page((target, text) => {
      const field = document.querySelector(target);
      if (!field || field.disabled) throw new Error("Unavailable field " + target);
      field.value = text;
      field.dispatchEvent(new Event("input", {bubbles: true}));
      field.dispatchEvent(new Event("change", {bubbles: true}));
    }, selector, value);
  }

  async text(selector, expected, timeout) {
    await until(() => this.page((target, value) => document.querySelector(target)?.textContent.includes(value), selector, expected),
      selector + " contains " + expected, timeout);
  }

  async readyControl(selector) {
    await until(() => this.page(target => {
      const item = document.querySelector(target);
      return item && !item.disabled && Boolean(item.getClientRects().length);
    }, selector), selector);
  }

  async picture(filename) {
    if (!screenshots) return;
    const response = await this.send("Page.captureScreenshot", {format: "png", captureBeyondViewport: false});
    writeFileSync(join(screenshots, filename), Buffer.from(response.data, "base64"));
  }
}

let server, chrome, browser, businessStatus;
let serverLog = "";
try {
  assert.equal(typeof WebSocket, "function", "Use Node.js 22 or later.");
  const executable = chromePath();
  assert(executable, "Configure CHROME_PATH to an installed Chromium browser.");
  const seeded = spawnSync(python, ["-m", "backend.seed"], {cwd: root, env, encoding: "utf8", windowsHide: true});
  assert.equal(seeded.status, 0, seeded.stderr || seeded.error?.message);
  const port = await freePort();
  const origin = "http://127.0.0.1:" + port;
  server = spawn(python, ["-m", "uvicorn", "scripts.browser_server:app", "--host", "127.0.0.1", "--port", String(port)],
    {cwd: root, env, windowsHide: true, stdio: ["ignore", "pipe", "pipe"]});
  server.stderr.on("data", chunk => { serverLog += chunk.toString(); });
  await until(async () => {
    try { return (await fetch(origin + "/api/config")).ok; }
    catch { return false; }
  }, "independent test server");

  const config = await fetch(origin + "/api/config").then(response => response.json());
  assert(config.model_configured, "Configure DEEPSEEK_API_KEY to run an online Chromium check.");
  const candidates = await fetch(origin + "/api/regions/beijing/strategies?product=" + encodeURIComponent("羽绒服"))
    .then(response => response.json());
  const nine = candidates.find(item => item.id === "PS-BJ-001" && item.matched);
  const second = candidates.find(item => item.id === "PS-BJ-003" && item.matched);
  assert(nine && second);
  const nineKey = nine.id + "@" + nine.version;
  const secondKey = second.id + "@" + second.version;
  const nineLabel = nine.id + " V" + nine.version;

  const profile = join(temporary, "profile");
  chrome = spawn(executable, [
    "--headless=new", "--disable-gpu", "--disable-background-networking", "--no-first-run",
    "--no-default-browser-check", "--remote-debugging-port=0", "--user-data-dir=" + profile, "about:blank",
  ], {windowsHide: true, stdio: "ignore"});
  const devTools = join(profile, "DevToolsActivePort");
  await until(() => existsSync(devTools), "Chromium DevToolsActivePort");
  const debugPort = readFileSync(devTools, "utf8").split(/\r?\n/)[0];
  const pages = await fetch("http://127.0.0.1:" + debugPort + "/json/list").then(response => response.json());
  browser = new BrowserConnection(pages.find(page => page.type === "page").webSocketDebuggerUrl);
  await browser.send("Runtime.enable");
  await browser.send("Log.enable");
  await browser.send("Network.enable");
  await browser.send("Page.enable");
  await browser.send("Emulation.setDeviceMetricsOverride", {width: 1440, height: 960, deviceScaleFactor: 1, mobile: false});
  await browser.send("Page.navigate", {url: origin});
  if (screenshots) mkdirSync(screenshots, {recursive: true});
  await browser.text("#page-title", "AI 经验中心");
  await browser.text("#progress-status", "已开放");
  assert(await browser.page(() => !document.documentElement.scrollWidth || document.documentElement.scrollWidth <= innerWidth));
  await browser.picture("01-overview.png");

  await browser.change("#region", "east");
  await browser.text("#progress-region", "华东区");
  await browser.readyControl("#region");
  await browser.click("#tab-library");
  await browser.text("#records", "换季积压风衣");
  assert(!(await browser.page(() => document.querySelector("#records").textContent.includes("羽绒服"))));
  await browser.change("#role", "regional");
  await browser.readyControl("#role");
  assert(await browser.page(() => document.querySelector("#top-manual").hidden));
  await browser.change("#role", "manager");
  await browser.readyControl("#region");
  await browser.change("#region", "south");
  await browser.text("#progress-status", "未开放");
  await browser.readyControl("#nav-simulation");
  await browser.click("#nav-simulation");
  await browser.text("#content", "区域模拟尚未开放");
  await browser.click("#nav-center");
  await browser.readyControl("#store");
  await browser.change("#store", "sc-nanshan");
  await browser.readyControl("#top-manual");
  await browser.click("#top-manual");
  await browser.readyControl("#experience-form [name=title]");
  await browser.change("#experience-form [name=title]", "南山门店薄外套换季促销");
  await browser.change("#experience-form [name=category]", "价格促销");
  assert(await browser.page(() => document.querySelector("[name=execution_status]").validity.valueMissing));
  await browser.change("#experience-form [name=execution_status]", "active");
  await browser.change("#experience-form [name=strategy_type]", "unit_discount");
  await browser.change("#experience-form [name=product]", "防泼水薄外套");
  await browser.change("#experience-form [name=scenario]", "南山连日阵雨，通勤客需要轻薄外套。");
  await browser.change("#experience-form [name=trigger]", "上一季薄外套库存积压，核心尺码仍齐全。");
  await browser.change("#experience-form [name=action]", "对上一季指定薄外套打九折。");
  await browser.change("#experience-form [name=discount_pct]", "90");
  await browser.change("#experience-form [name=outcome]", "店长观察到顾客更愿意试穿。");
  await browser.click("#experience-form [name=confirmed]");
  await browser.change("#experience-form [name=markdown_amount]", "30");
  await browser.click("#confirm-draft");
  await browser.text("#editor-error", "二选一");
  assert.equal(browser.httpErrors.length, 0, "The browser must reject dual prices before sending");
  await browser.change("#experience-form [name=markdown_amount]", "");
  await browser.change("#experience-form [name=discount_pct]", "85");
  await browser.click("#confirm-draft");
  await browser.text("#editor-error", "经营动作中的价格");
  assert.equal(browser.httpErrors.length, 0, "The browser must reject a simple action-price conflict before sending");
  await browser.change("#experience-form [name=action]", "外套不打折");
  await browser.click("#confirm-draft");
  await browser.text("#editor-error", "原价或未优惠");
  await browser.readyControl("#confirm-draft");
  await browser.text("#progress-status", "未开放");
  assert.deepEqual(await browser.page(() => [...document.querySelectorAll(".criterion strong")].map(node => node.textContent)), ["1", "1", "0"]);
  await browser.send("Emulation.setDeviceMetricsOverride", {width: 1440, height: 1540, deviceScaleFactor: 1, mobile: false});
  await browser.picture("02-experience-card.png");
  await browser.change("#experience-form [name=action]", "对上一季指定薄外套打九折，其他款按常规售价。");
  await browser.click("#confirm-draft");
  await browser.text("#editor-error", "确认前请复核以下内容");
  await browser.readyControl("#confirm-draft");
  await browser.text("#progress-status", "未开放");
  assert.deepEqual(await browser.page(() => [...document.querySelectorAll(".criterion strong")].map(node => node.textContent)), ["1", "1", "0"]);

  await browser.change("#experience-form [name=title]", "南山多件优惠案例");
  await browser.change("#experience-form [name=action]", "外套两件及以上打九折");
  await browser.change("#experience-form [name=trigger]", "每单至少两件，消费满300才可使用");
  await browser.change("#experience-form [name=discount_pct]", "90");
  await browser.click("#confirm-draft");
  await browser.text("#detail-title", "南山多件优惠案例");
  await browser.text("#dialog-content", "额外购买条件");
  assert.deepEqual(await browser.page(() => [...document.querySelectorAll(".criterion strong")].map(node => node.textContent)), ["2", "2", "0"]);
  await browser.text("#progress-status", "未开放");
  await browser.click("#close-detail");
  await browser.readyControl("#top-manual");
  await browser.click("#top-manual");
  await browser.readyControl("#experience-form [name=title]");
  await browser.change("#experience-form [name=title]", "南山门店薄外套换季促销");
  await browser.change("#experience-form [name=category]", "价格促销");
  await browser.change("#experience-form [name=execution_status]", "active");
  await browser.change("#experience-form [name=strategy_type]", "unit_discount");
  await browser.change("#experience-form [name=product]", "防泼水薄外套");
  await browser.change("#experience-form [name=action]", "单件薄外套打九折");
  await browser.change("#experience-form [name=discount_pct]", "90");
  await browser.change("#experience-form [name=outcome]", "店长观察到顾客更愿意试穿。");
  await browser.click("#experience-form [name=confirmed]");
  await browser.click("#confirm-draft");
  await browser.text("#detail-title", "南山门店薄外套换季促销");
  await browser.text("#dialog-content", "已执行且当前适用");
  await browser.text("#progress-status", "已开放");
  await browser.click("#close-detail");
  await browser.send("Emulation.setDeviceMetricsOverride", {width: 1440, height: 960, deviceScaleFactor: 1, mobile: false});
  await browser.text("#records", "南山门店薄外套换季促销");
  await browser.picture("03-region-library.png");

  await browser.change("#filters [name=q]", "南山门店薄外套");
  await browser.click("#filters button");
  await browser.text("#records", "南山门店薄外套换季促销");
  assert.equal(await browser.page(() => document.querySelectorAll("#records article").length), 1);
  await browser.click("#records [data-detail]");
  await browser.readyControl("#edit-experience");
  await browser.click("#edit-experience");
  await browser.text("#content h2", "更新经验");
  await browser.change("#experience-form [name=execution_status]", "active");
  await browser.change("#experience-form [name=strategy_type]", "unit_discount");
  await browser.change("#experience-form [name=outcome]", "店长补充：顾客更愿意问尺码与防水等级。");
  await browser.click("#experience-form [name=confirmed]");
  await browser.click("#confirm-draft");
  await browser.text("#dialog-content .section-head p", "V2");
  await browser.click("#dialog-content details:first-of-type > summary");
  await browser.click(".history [data-version='1']");
  await browser.text("#dialog-content .section-head p", "V1");
  await browser.text("#dialog-content", "店长观察到顾客更愿意试穿。");
  await browser.picture("04-version-history.png");
  await browser.click("#close-detail");

  await browser.click("#nav-simulation");
  await browser.text("#content", "平行门店对比");
  assert.deepEqual(await browser.page(() => [...document.querySelectorAll(".criterion strong")].map(node => node.textContent)), ["2", "3", "1"]);
  await browser.picture("05-simulation-open.png");
  await browser.send("Page.reload");
  await browser.readyControl("#region");
  await browser.change("#region", "south");
  await browser.text("#progress-region", "华南区");
  await browser.readyControl("#region");
  await browser.text("#content", "平行门店对比");
  await browser.text("#progress-status", "已开放");
  await browser.click("#nav-contribution");
  await browser.text("#content", "贡献店长");
  await browser.send("Emulation.setDeviceMetricsOverride", {width: 390, height: 844, deviceScaleFactor: 1, mobile: true});
  await browser.click("#nav-center");
  await browser.text("#content", "记录一线经营经验");
  assert(await browser.page(() => document.documentElement.scrollWidth <= innerWidth), "Horizontal overflow at 390 px");
  await browser.send("Emulation.setDeviceMetricsOverride", {width: 1440, height: 960, deviceScaleFactor: 1, mobile: false});
  await browser.readyControl("#chat-message");
  await browser.change("#chat-message", "去年冬天厚羽绒服滞销。库存超过一百件才做促销。我给积压的旧款厚羽绒服打折。新品不参加。店长观察到顾客更愿意试穿。");
  await browser.click("#composer button[type=submit]");
  await browser.text("#chat-window .chat-message.assistant", "AI 追问", 70000);
  await browser.readyControl("#chat-message");
  await browser.change("#chat-message", "九折");
  await browser.click("#composer button[type=submit]");
  await browser.text("#content h2", "确认经验卡片", 70000);
  assert.equal(await browser.page(() => document.querySelector("[name=discount_pct]").value), "90");
  const review = await browser.page(() => [...document.querySelectorAll(".banner.error li")].map(item => item.textContent));
  if (review.some(text => text.startsWith("适用场景："))) {
    await browser.change("#experience-form [name=scenario]", "");
    await browser.page(() => {
      for (const input of document.querySelectorAll("[data-turn=scenario],[data-quote=scenario]")) input.value = "";
    });
  }
  if (review.some(text => text.startsWith("经营动作："))) {
    await browser.page(() => {
      const turns = [...document.querySelectorAll("[data-turn=action]")];
      const quotes = [...document.querySelectorAll("[data-quote=action]")];
      const quote = "我给积压的旧款厚羽绒服打折。";
      if (!quotes.some(input => input.value.includes(quote))) {
        const vacant = quotes.findIndex(input => !input.value);
        if (vacant < 0) throw new Error("经营动作没有可补录的原文依据位置。");
        turns[vacant].value = "1";
        quotes[vacant].value = quote;
      }
    });
  }
  await browser.change("#experience-form [name=execution_status]", "active");
  await browser.change("#experience-form [name=strategy_type]", "unit_discount");
  await browser.click("#experience-form [name=confirmed]");
  await browser.click("#confirm-draft");
  await until(() => browser.page(() => {
    const error = document.querySelector("#editor-error");
    if (error && !error.hidden) throw new Error(error.textContent);
    return document.querySelector("#dialog-content")?.textContent.includes("AI 提取，经店长确认");
  }), "interview confirmation");
  console.log(live ? "Real browser DeepSeek interview: PASS." : "Browser interview, explicit test fixture: PASS.");
  await browser.send("Emulation.setDeviceMetricsOverride", {width: 1440, height: 1160, deviceScaleFactor: 1, mobile: false});
  await browser.readyControl("#region");
  await browser.change("#region", "beijing");
  await browser.readyControl("#role");
  await browser.change("#role", "regional");
  await browser.readyControl("#nav-simulation");
  await browser.click("#nav-simulation");
  await browser.text("#content", "平行门店对比");
  await browser.text("#store-card-2", "85% 实付");
  await browser.page(() => {
    const native = window.fetch.bind(window);
    window.restoreMatchFetch = () => { window.fetch = native; };
    window.fetch = (...args) => native(...args).then(response => {
      const url = new URL(args[0], location.origin);
      if (url.pathname.endsWith("/strategies") && url.searchParams.get("product") === "羽绒服") {
        return new Promise(resolve => { window.releaseOldMatch = () => resolve(response); });
      }
      return response;
    });
  });
  await browser.change("#param-product", "羽绒服");
  await browser.click("#match-strategies");
  await until(() => browser.page(() => typeof window.releaseOldMatch === "function"), "old matching response held");
  await browser.change("#param-product", "牛仔裤");
  await browser.text("#match-feedback", "请重新匹配");
  assert(await browser.page(() => document.querySelector("#save-simulation").disabled &&
    document.querySelector("#analyze-simulation").disabled && !document.querySelector("#policy-0").value));
  await browser.click("#match-strategies");
  await browser.text("#match-feedback", "未找到匹配");
  await browser.page(() => { window.releaseOldMatch(); window.restoreMatchFetch(); });
  await delay(180);
  assert(await browser.page(() => !document.querySelector("#policy-0").value &&
    document.querySelector("#match-feedback").textContent.includes("未找到匹配")));
  await browser.change("#policy-0", nineKey);
  await browser.text("#simulation-feedback", "探索风险");
  assert(await browser.page(() => document.querySelector("#save-simulation").disabled));
  await browser.click("#explore-0");
  await browser.text("#store-card-1", "探索情景");
  await browser.change("#param-product", "新品羽绒服");
  await browser.click("#match-strategies");
  await browser.text("#match-feedback", "未找到匹配");
  assert(await browser.page(() => !document.querySelector("#policy-0").value));
  await browser.change("#param-product", "断码羽绒服");
  await browser.click("#match-strategies");
  await browser.text("#match-feedback", "未找到匹配");
  await browser.change("#param-product", "非断码旧款羽绒服");
  await browser.click("#match-strategies");
  await browser.text("#match-feedback", "命中 2 条");
  await browser.change("#param-product", "羽绒服");
  await browser.change("#plan-form [name=demand]", "只处理旧款，新品不参与");
  await browser.click("#match-strategies");
  await browser.text("#match-feedback", "命中 2 条");
  await browser.change("#plan-form [name=demand]", "北京区想消化羽绒服库存，尽量保证毛利润。");
  await browser.click("#match-strategies");
  await browser.text("#match-feedback", "命中 2 条");
  await browser.change("#policy-0", nineKey);
  await browser.change("#policy-1", secondKey);
  await browser.text("#store-card-1", "¥10,800");
  await browser.text("#store-card-1", "¥3,600");
  await browser.text("#store-card-1", "−¥400");
  await browser.text("#profit-notes", "67 件");
  await browser.change("#param-baseline_sales", "200");
  await browser.text("#simulation-feedback", "基准销量不能超过期初库存");
  assert(await browser.page(() => document.querySelector("#save-simulation").disabled));
  await browser.change("#param-baseline_sales", "60");
  await browser.change("#rate-value-0", "65.83");
  await browser.text("#store-card-1", "99 件");
  assert.equal(await browser.page(() => document.querySelector(".inventory-cap").dataset.rate), "65.84");
  await browser.change("#rate-value-0", "65.84");
  await browser.text("#store-card-1", "100 件");
  await browser.change("#param-baseline_sales", "50");
  await browser.change("#rate-value-0", "20");
  await browser.text("#store-card-1", "¥3,600");
  assert.equal(await browser.page(() => document.querySelector("#store-card-1").dataset.revenue), "10800");
  assert.equal(await browser.page(() => document.querySelectorAll(".sensitivity-line").length), 2);
  assert(await browser.page(() => document.documentElement.scrollWidth <= innerWidth));
  await browser.picture("06-comparison.png");
  const pointBefore = await browser.page(() => document.querySelector(".selected-point").getAttribute("cy"));
  await browser.change("#rate-range-0", "30");
  await browser.text("#store-card-1", "¥3,900");
  assert.notEqual(await browser.page(() => document.querySelector(".selected-point").getAttribute("cy")), pointBefore);
  assert.equal(await browser.page(() => document.querySelector(".selected-point").dataset.gross), "3900");
  await browser.page(() => document.querySelector("#sensitivity-chart").scrollIntoView({block: "center"}));
  await browser.picture("07-sensitivity.png");
  if (!businessLive) {
    await browser.click("#analyze-simulation");
    await browser.text("#analysis-output", "计算结果已保留");
    await browser.text("#store-card-1", "¥3,900");
    assert(!(await browser.page(() => document.querySelector("#analysis-output").textContent.includes("方案一定赚钱"))));
  }
  await browser.change("#rate-range-0", "20");
  await browser.text("#store-card-1", "¥3,600");
  await browser.readyControl("#analyze-simulation");
  await browser.click("#analyze-simulation");
  await until(() => browser.page(() => Boolean(document.querySelector("#analysis-output .analysis-copy, #analysis-output .banner.error"))),
    "business analysis settled", 45000);
  const analysisText = await browser.page(() => ({
    text: document.querySelector("#analysis-output").textContent.trim(),
    passed: Boolean(document.querySelector("#analysis-output .analysis-copy")),
  }));
  businessStatus = analysisText;
  if (analysisText.passed) {
    assert(analysisText.text.includes(nineLabel) && analysisText.text.includes("¥10,800") &&
           analysisText.text.includes("¥3,600") && analysisText.text.includes("风险"));
  } else if (!businessLive) {
    throw new Error(analysisText.text);
  }
  await browser.readyControl("#save-simulation");
  await browser.click("#save-simulation");
  await browser.text("#history-detail", nineLabel);
  const id = await browser.page(() => document.querySelector("#history-detail h3").textContent.split(" · ")[0]);
  const snapshot = await fetch(origin + "/api/regions/beijing/simulations/" + id).then(response => response.json());
  const classic = snapshot.result.stores[1];
  assert.deepEqual([classic.price, classic.sales, classic.revenue, classic.gross_profit, classic.remaining,
    classic.delta.revenue, classic.delta.gross_profit, classic.threshold.units, classic.threshold.uplift],
    [180, 60, 10800, 3600, 40, 800, -400, 67, 34]);
  if (analysisText.passed) {
    assert.deepEqual(new Set(snapshot.analysis.scenarios.map(item => item.key)), new Set([nineKey, secondKey]));
    assert(snapshot.analysis.scenarios.every(item => item.risk && item.trial));
    await browser.text("#history-analysis", nineLabel);
  } else {
    assert.equal(snapshot.analysis, null);
  }
  await browser.change("#rate-range-0", "30");
  await browser.text("#analysis-output", "参数已更新");
  assert(!(await browser.page(() => Boolean(document.querySelector("#analysis-output .analysis-copy")))));
  await browser.text("#store-card-1", "¥3,900");
  await browser.change("#role", "manager");
  await browser.readyControl("#role");
  await browser.click("#nav-center");
  await browser.readyControl("#tab-library");
  await browser.click("#tab-library");
  await browser.readyControl('[data-detail="PS-BJ-001"]');
  await browser.click('[data-detail="PS-BJ-001"]');
  await browser.readyControl("#edit-experience");
  await browser.click("#edit-experience");
  await browser.text("#content h2", "更新经验");
  await browser.change("#experience-form [name=action]", "给长款羽绒服打八五折");
  await browser.change("#experience-form [name=discount_pct]", "85");
  await browser.change("#experience-form [name=execution_status]", "active");
  await browser.change("#experience-form [name=strategy_type]", "unit_discount");
  await browser.click("#experience-form [name=confirmed]");
  await browser.click("#confirm-draft");
  await browser.text("#dialog-content .section-head p", "V" + (nine.version + 1));
  await browser.click("#close-detail");
  await browser.change("#role", "regional");
  await browser.readyControl("#nav-simulation");
  await browser.click("#nav-simulation");
  await browser.readyControl("#simulation-history summary");
  await browser.click("#simulation-history summary");
  await browser.readyControl(`[data-history="${id}"]`);
  await browser.click(`[data-history="${id}"]`);
  await browser.text("#history-detail", nineLabel);
  await browser.text("#history-detail", "¥3,600");
  if (analysisText.passed) await browser.text("#history-analysis", nineLabel);
  await browser.click("#rerun-history");
  await browser.text("#store-card-1", nine.id + " V" + (nine.version + 1));

  await browser.click("#nav-contribution");
  await browser.readyControl("#pilot-simulation");
  await browser.change("#pilot-simulation", id);
  await browser.text("#pilot-strategy", nineLabel);
  await browser.change("#pilot-strategy", nineKey);
  await browser.change("#pilot-register [name=start]", "2026-01-01");
  await browser.change("#pilot-register [name=end]", "2026-01-07");
  await browser.click("#pilot-register button[type=submit]");
  await browser.text(".trial-card", "待复核");
  await browser.click(".trial-card details:nth-of-type(1) summary");
  await browser.change(".trial-outcome [name=control_profit]", "4000");
  await browser.change(".trial-outcome [name=trial_profit]", "4750");
  await browser.change(".trial-outcome [name=extra_cost]", "100");
  await browser.change(".trial-outcome [name=return_impact]", "70");
  await browser.change(".trial-outcome [name=other_factors]", "同期天气接近，客流结构仍需复核");
  await browser.click(".trial-outcome button");
  await browser.text(".trial-card", "¥580");
  await browser.click(".trial-card details:nth-of-type(2) summary");
  await browser.change(".trial-review [name=state]", "effective");
  await browser.change(".trial-review [name=note]", "人工核对经营数据与对照条件");
  await browser.click(".trial-review button");
  await browser.readyControl(".nominate");
  await browser.click(".nominate");
  await browser.text(".trial-card", "已提名");
  const duplicate = await browser.page(() => {
    const id = document.querySelector(".trial-card").dataset.trial;
    return api("/pilots/" + id + "/nominate", scope());
  });
  assert(duplicate.duplicate);
  assert(await browser.page(() => !document.querySelector(".nominate")));
  await browser.picture("08-contributions.png");

  await browser.change("#region", "east");
  await browser.readyControl("#region");
  await browser.text("#content", "贡献店长");
  assert(await browser.page(() => !document.querySelector(".trial-card")));
  await browser.change("#region", "south");
  await browser.readyControl("#region");
  await browser.send("Emulation.setDeviceMetricsOverride", {width: 390, height: 844, deviceScaleFactor: 1, mobile: true});
  await browser.click("#nav-simulation");
  await browser.text("#content", "平行门店对比");
  assert(await browser.page(() => document.documentElement.scrollWidth <= innerWidth));

  const expectedAnalysisFailure = !businessLive;
  const analysisErrors = browser.httpErrors.filter(response => new URL(response.url).pathname === "/api/operations/analyze");
  assert.equal(analysisErrors.length, Number(expectedAnalysisFailure || !businessStatus.passed));
  if (expectedAnalysisFailure) assert.equal(analysisErrors[0].status, 502);
  assert.deepEqual(browser.errors.filter(message => !analysisErrors.some(response =>
    message.startsWith("Failed to load resource: the server responded with a status of " + response.status)
      && message.endsWith("(" + response.url + ")"))), []);
  assert(!/ERROR:|Traceback/.test(serverLog), serverLog);
  assert.deepEqual(browser.httpErrors.filter(response => !analysisErrors.includes(response))
    .map(response => [new URL(response.url).pathname.endsWith("/confirm"), response.status]), [[true, 422], [true, 422]]);
  console.log("Chromium E2E: experience, region gate, matching, exploration, three stores, stock cap, slider, history, pilot, duplicate nomination, console and mobile.");
  if (screenshots) console.log("Saved 8 screenshots.");
  if (businessLive && !businessStatus.passed) throw new Error("Online DeepSeek validation failed: " + businessStatus.text);
  console.log(businessLive ? "Business analysis (online): PASS, saved, read from history and cleared on change."
    : "Business analysis (test double): PASS, including expected 502 and chart fallback.");
} catch (error) {
  console.error(error);
  if (serverLog) console.error(serverLog);
  process.exitCode = 1;
} finally {
  if (browser) browser.socket.close();
  for (const child of [chrome, server]) {
    if (child && child.exitCode === null) {
      const exit = new Promise(resolve => child.once("exit", resolve));
      child.kill();
      await Promise.race([exit, delay(2500)]);
    }
  }
  try { rmSync(temporary, {recursive: true, force: true, maxRetries: 4, retryDelay: 150}); }
  catch (error) { console.warn("Temporary browser workspace cleanup:", error.code); }
}

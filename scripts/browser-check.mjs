// 使用本机 Chromium 与 Node.js WebSocket。验收数据始终写入临时 SQLite。
import assert from "node:assert/strict";
import {spawn, spawnSync} from "node:child_process";
import {copyFileSync, existsSync, mkdtempSync, mkdirSync, readdirSync, readFileSync, rmSync, writeFileSync} from "node:fs";
import {createServer} from "node:net";
import {tmpdir} from "node:os";
import {dirname, join, resolve} from "node:path";
import {setTimeout as delay} from "node:timers/promises";
import {fileURLToPath} from "node:url";

const root = dirname(dirname(fileURLToPath(import.meta.url)));
const args = process.argv.slice(2);
const live = args.includes("--live");
const businessLive = args.includes("--business-live");
const delayedConfirm = args.includes("--race-special");
const screenshots = resolve(args.find(arg => !arg.startsWith("--")) || join(root, "review", "screenshots", "stage05_1"));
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
  const legacyPath = process.env.PARALLELSTORE_STAGE04_LEGACY_DB;
  const legacyManifest = process.env.PARALLELSTORE_STAGE04_MANIFEST;
  if (legacyPath || legacyManifest) {
    assert(legacyPath && legacyManifest, "Set both paths to the isolated Stage 04 migration fixture.");
    copyFileSync(legacyPath, env.PARALLELSTORE_DB);
  }
  const seeded = spawnSync(python, ["-m", "backend.enterprise_seed", "--as-of", "2026-12-26"], {cwd: root, env, encoding: "utf8", windowsHide: true});
  assert.equal(seeded.status, 0, seeded.stderr || seeded.error?.message);
  const adopted = spawnSync(python, ["-m","scripts.pilot_adoption_check","--browser"],
    {cwd:root,env,encoding:"utf8",windowsHide:true});
  assert.equal(adopted.status,0,adopted.stderr || adopted.error?.message);
  const port = await freePort();
  const origin = "http://127.0.0.1:" + port;
  server = spawn(python, ["-m", "scripts.browser_server", "--port", String(port)],
    {cwd: root, env, windowsHide: true, stdio: ["ignore", "pipe", "pipe"]});
  server.stderr.on("data", chunk => { serverLog += chunk.toString(); });
  await until(async () => {
    try { return (await fetch(origin + "/api/config")).ok; }
    catch { return false; }
  }, "independent test server");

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
  mkdirSync(screenshots, {recursive: true});
  await browser.text("#page-title", "AI 经验中心");
  await browser.text("#progress-status", "已开放");
  assert(await browser.page(() => !document.documentElement.scrollWidth || document.documentElement.scrollWidth <= innerWidth));
  await browser.picture("01-overview.png");
  await browser.click("#nav-simulation");
  const allStores = {beijing: ["bj-xidan", "bj-wangjing"], east: ["ec-xujiahui", "ec-hubin"], south: ["sc-tianhe", "sc-nanshan"]};
  for (const [region, stores] of Object.entries(allStores)) {
    await browser.readyControl("#region");
    if (await browser.page(() => document.querySelector("#region").value) !== region) await browser.change("#region", region);
    await browser.readyControl("#profile-store");
    for (const store of stores) {
      await browser.change("#profile-store", store);
      await until(() => browser.page(id => document.querySelector("#profile-output")?.dataset.store === id &&
        document.querySelectorAll("#profile-output figure").length === 4, store), "profile " + store);
    }
  }
  await browser.text("#content", "区域模拟尚未开放");
  for (const days of ["7", "90", "365", "30"]) {
    await browser.change("#profile-period", days);
    await until(() => browser.page(count => document.querySelector("#profile-output")?.dataset.days === count, days), "period " + days);
  }
  await browser.picture("09-store-profile.png");
  const lastDay = await browser.page(() => document.querySelector("#profile-window").textContent.match(/\d{4}-\d{2}-\d{2}/g).at(-1));
  const firstDay = new Date(Date.parse(lastDay) - 2*86400000).toISOString().slice(0,10);
  await browser.click("#nav-center");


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
  const config = await fetch(origin + "/api/config").then(response => response.json());
  if (config.model_configured) {
    await browser.send("Emulation.setDeviceMetricsOverride", {width: 1440, height: 960, deviceScaleFactor: 1, mobile: false});
    await browser.readyControl("#chat-message");
    await browser.change("#chat-message", "去年冬天厚羽绒服滞销。库存超过一百件才做促销。我给积压的旧款厚羽绒服打折。新品不参加。店长观察到顾客更愿意试穿。仅晴天执行。" + (live ? "" : "不在雨天执行。") + "实际执行从" + firstDay + "至" + lastDay + "。");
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
    if (review.length) console.log("Browser draft review:", JSON.stringify(review));
    await browser.change("#experience-form [name=execution_status]", "active");
    await browser.change("#experience-form [name=strategy_type]", "unit_discount");
    if (!live) {
      assert.equal(await browser.page(() => document.querySelector('[name="ctx-weather_requirement"]').value), "required");
      await browser.text("#content", "适用天气缺少支持该字段的原文");
      await browser.click("#experience-form [name=confirmed]");
      await browser.click("#confirm-draft");
      await browser.text("#editor-error", "适用天气缺少支持该字段的原文");
      await browser.picture("15-grounding-rejected.png");
      await browser.change('[name="ctx-weather"]', "sunny");
      await browser.click("#context-editor details summary");
      await browser.change('[data-ctx-quote="weather"]', "仅晴天执行");
      await browser.click("#experience-form [name=confirmed]");
      await browser.text("#history-preview", "3 个商品日");
      await browser.readyControl('[name="link_history"]');
      await browser.click('[name="link_history"]');
      await browser.click('[name="allow_share"]');
      await browser.picture("10-history-link.png");
    }
    await browser.click("#experience-form [name=confirmed]");
    await browser.click("#confirm-draft");
    await until(() => browser.page(() => {
      const error = document.querySelector("#editor-error");
      if (error && !error.hidden) throw new Error(error.textContent);
      return document.querySelector("#dialog-content")?.textContent.includes("AI 提取，经店长确认");
    }), "real DeepSeek confirmation");
    if (!live) await browser.text("#linked-history", "3 个商品日");
    await browser.click("#close-detail");
    console.log(live ? "Real browser DeepSeek interview: PASS." : "Browser interview, explicit test fixture: PASS.");
  } else {
    console.log(live ? "Real browser DeepSeek interview: SKIPPED (missing DEEPSEEK_API_KEY)."
      : "Real browser DeepSeek interview: not requested in this browser run.");
  }
  await browser.send("Emulation.setDeviceMetricsOverride", {width: 1440, height: 1160, deviceScaleFactor: 1, mobile: false});
  await browser.readyControl("#region");
  await browser.change("#region", "beijing");
  await browser.readyControl("#role");
  await browser.change("#role", "regional");
  await browser.readyControl("#role");
  if (!live) {
    await browser.click("#nav-center");
    await browser.readyControl("#tab-library");
    await browser.click("#tab-library");
    await browser.click(".shared-panel > summary");
    await browser.readyControl("#shared-filters [name=region]");
    await browser.change("#shared-filters [name=region]", "south");
    await browser.change("#shared-filters [name=category]", "down");
    await browser.click("#shared-filters button");
    await browser.text("#shared-results", "旧款羽绒服促销");
    await browser.text("#shared-results", "必须满足");
    assert(!(await browser.page(() => document.querySelector("#shared-results").textContent.includes("3 个商品日"))));
    await browser.picture("11-shared-strategies.png");
  }
  if (!live) {
    const entry = await fetch(origin + "/api/regions/south/experiences").then(r => r.json())
      .then(rows => rows.find(row => row.title === "旧款羽绒服促销"));
    assert(entry);
    await browser.change("#region", "south");
    await browser.readyControl("#region");
    await browser.change("#role", "manager");
    await browser.readyControl("#store");
    await browser.change("#store", entry.store_id);
    await browser.readyControl("#tab-library");
    await browser.click("#tab-library");
    const detail = '[data-detail="' + entry.id + '"]';
    await browser.readyControl(detail);
    await browser.click(detail);
    await browser.readyControl("#edit-experience");
    await browser.click("#edit-experience");
    await browser.text("#content h2", "更新经验");
    assert(!(await browser.page(() => document.querySelector('[name="allow_share"]').checked)));
    await browser.change('[name="execution_status"]', "active");
    await browser.change('[name="strategy_type"]', "unit_discount");
    await browser.click('[name="confirmed"]');
    await browser.click("#confirm-draft");
    await browser.text("#dialog-content .section-head p", "V2");
    await browser.click("#close-detail");
    const latest = await fetch(origin + "/api/regions/south/experiences/" + entry.id).then(response => response.json());
    assert.equal(latest.version, 2);
    assert.equal(latest.allow_share, false);
    await browser.change("#region", "beijing");
    await browser.readyControl("#role");
    await browser.change("#role", "regional");
    await browser.readyControl("#role");
    await browser.readyControl("#tab-library");
    await browser.click("#tab-library");
    await browser.click(".shared-panel > summary");
    await browser.readyControl("#shared-filters button");
    await browser.change("#shared-filters [name=region]", "south");
    await browser.change("#shared-filters [name=category]", "down");
    await browser.click("#shared-filters button");
    await browser.text("#shared-results", "没有符合条件的共享经验");
    await browser.picture("14-share-withdrawn.png");
  }
  await browser.readyControl("#nav-simulation");
  await browser.click("#nav-simulation");
  await browser.text("#content", "平行门店对比");
  await browser.text("#store-card-2", "85% 实付");
  await browser.change("#rate-range-0", "30");
  await browser.text("#store-card-1", "¥3,900");
  await browser.change("#profile-store", "bj-wangjing");
  await until(() => browser.page(() => document.querySelector("#profile-output")?.dataset.store === "bj-wangjing"), "target switch");
  await browser.text("#store-card-1", "¥3,600");
  await browser.change("#profile-store", "bj-xidan");
  await until(() => browser.page(() => document.querySelector("#profile-output")?.dataset.store === "bj-xidan"), "target switch back");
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
  if (!live && !businessLive) {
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

  // 用活动接口给出与当前验收库一致的实际执行窗口，四种结果都由卡片预览请求核验。
  await browser.send("Emulation.setDeviceMetricsOverride", {width: 1440, height: 1070, deviceScaleFactor: 1, mobile: false});
  await browser.change("#region", "beijing");
  await browser.readyControl("#role");
  await browser.change("#role", "manager");
  await browser.readyControl("#nav-center");
  await browser.click("#nav-center");
  await browser.readyControl("#top-manual");
  await browser.click("#top-manual");
  await browser.readyControl("#experience-form [name=title]");
  const cases = await fetch(origin + "/api/regions/beijing/stores/bj-xidan/history/marketing?product_id=SKU-DOWN").then(r => r.json());
  const known = cases.filter(row => row.implemented && !row.concurrent && row.discount_pct===90 && row.net_units>0).at(-1);
  assert(known);
  await browser.change('[name="title"]', "核对合成九折活动");
  await browser.change('[name="category"]', "价格促销");
  await browser.change('[name="product"]', "旧款羽绒服");
  await browser.change('[name="action"]', "给旧款羽绒服打九折");
  await browser.change('[name="strategy_type"]', "unit_discount");
  await browser.change('[name="execution_status"]', "active");
  await browser.change('[name="discount_pct"]', "90");
  await browser.click("#context-editor > summary");
  await browser.change('[name="ctx-product_id"]', "SKU-DENIM");
  await browser.change('[name="ctx-category_id"]', "denim");
  await browser.change('[name="ctx-executed_from"]', known.starts_on);
  await browser.change('[name="ctx-executed_to"]', known.ends_on);
  await browser.text("#history-preview", "与所选标准商品");
  assert(await browser.page(() => document.querySelector('[name="link_history"]').disabled));
  await browser.click('[name="confirmed"]');
  await browser.click("#confirm-draft");
  await browser.text("#editor-error", "与所选标准商品");
  await browser.change('[name="ctx-product_id"]', "SKU-DOWN");
  await browser.change('[name="ctx-category_id"]', "down");
  await browser.text("#history-preview", "执行记录匹配");
  await browser.picture("12-history-match.png");
  await browser.change('[name="action"]', "旧款羽绒服第二件打九折");
  await browser.text("#history-preview", "复杂促销");
  assert(await browser.page(() => Boolean(document.querySelector('#history-preview [data-history-status="conflict"]'))));
  await browser.picture("16-complex-offer.png");
  await browser.change('[name="action"]', "旧款羽绒服九折，同时发放会员券");
  await browser.text("#history-preview", "仅同期经营记录");
  await browser.click('[name="link_history"]');
  await browser.click("#confirm-draft");
  await browser.text("#linked-history", "仅同期经营记录");
  await browser.click("#close-detail");
  await browser.click("#top-manual");
  await browser.readyControl('#experience-form [name="title"]');
  await browser.change('[name="title"]', "核对不可归因的历史条件");
  await browser.change('[name="category"]', "价格促销");
  await browser.change('[name="product"]', "旧款羽绒服");
  await browser.change('[name="action"]', "给旧款羽绒服打九折");
  await browser.change('[name="strategy_type"]', "unit_discount");
  await browser.change('[name="execution_status"]', "active");
  await browser.change('[name="discount_pct"]', "90");
  await browser.click("#context-editor > summary");
  await browser.change('[name="ctx-product_id"]', "SKU-DOWN");
  await browser.change('[name="ctx-category_id"]', "down");
  await browser.change('[name="ctx-executed_from"]', known.starts_on);
  await browser.change('[name="ctx-executed_to"]', known.ends_on);
  await browser.change('[name="ctx-required_conditions"]', "期初库存至少1件且仅限会员");
  await browser.text("#history-preview", "仅限会员");
  assert(await browser.page(() => Boolean(document.querySelector('#history-preview [data-history-status="period_only"]'))));
  await browser.change('[name="ctx-required_conditions"]', "");
  await browser.change('[name="trigger"]', "气温不超过零下三十度");
  await browser.text("#history-preview", "历史温度不符合");
  await browser.picture("17-hard-condition.png");
  await browser.change('[name="trigger"]', "");
  await browser.change('[name="discount_pct"]', "85");
  await browser.change('[name="action"]', "给旧款羽绒服打八五折");
  await browser.text("#history-preview", "实际成交价格与经验价格不符");
  assert(await browser.page(() => Boolean(document.querySelector('#history-preview [data-history-status="conflict"]'))));
  await browser.picture("13-history-conflict.png");
  await browser.change('[name="execution_status"]', "unknown");
  await browser.change('[name="discount_pct"]', "");
  await browser.text("#history-preview", "仅同期经营记录");
  await browser.change('[name="ctx-executed_from"]', "2020-01-04");
  await browser.change('[name="ctx-executed_to"]', "2020-01-06");
  await browser.text("#history-preview", "无历史记录");
  await browser.click("#cancel-draft");
  await browser.readyControl("#top-manual");

  // 在真实页面记录预览请求。专项模式在服务端已经确认后延迟浏览器收到响应。
  await browser.page(delayMs => {
    const nativeFetch=window.fetch.bind(window);
    window.historyRace={sent:0, delayMs, hold:false, aborted:false};
    window.fetch=async (...args) => {
      const path=String(args[0]), race=window.historyRace;
      const isPreview=path.endsWith("/experience-history-preview");
      const hold=isPreview && race.hold;
      if (isPreview) {
        race.sent++;
        if (hold) race.hold=false;
      }
      const answer=await nativeFetch(...args);
      if (hold) {
        const signal=args[1]?.signal;
        await new Promise(resolve => { race.release=resolve; });
        race.aborted=Boolean(signal?.aborted);
      }
      if (race.delayMs && path.endsWith("/confirm") && answer.ok) {
        await new Promise(resolve=>setTimeout(resolve,race.delayMs));
      }
      return answer;
    };
  },delayedConfirm ? 350 : 0);

  async function raceDraft(title) {
    await browser.readyControl("#top-manual");
    await browser.click("#top-manual");
    await browser.readyControl('[name="title"]');
    for (const [key,value] of Object.entries({title,category:"价格促销",product:"旧款羽绒服",
      action:"给旧款羽绒服打九折",strategy_type:"unit_discount",execution_status:"active",discount_pct:"90",
      "ctx-product_id":"SKU-DOWN","ctx-category_id":"down","ctx-executed_from":known.starts_on,"ctx-executed_to":known.ends_on})) {
      await browser.change('[name="'+key+'"]',value);
    }
    await browser.text("#history-preview","执行记录匹配");
  }

  await raceDraft("快速编辑后确认");
  const beforeSave=await browser.page(() => window.historyRace.sent);
  await browser.page(() => {
    const input=document.querySelector('[name="action"]');
    input.value="给旧款羽绒服单件打九折";
    input.dispatchEvent(new Event("input",{bubbles:true}));
    document.querySelector('[name="confirmed"]').checked=true;
    document.querySelector("#confirm-draft").click();
  });
  await browser.text("#detail-title","快速编辑后确认");
  await delay(225);
  assert.equal(await browser.page(() => window.historyRace.sent),beforeSave);
  await browser.picture("18-rapid-save.png");
  await browser.click("#close-detail");

  await raceDraft("快速编辑后取消");
  const beforeCancel=await browser.page(() => window.historyRace.sent);
  await browser.page(() => {
    const input=document.querySelector('[name="action"]');
    input.value="仅晴天给旧款羽绒服打九折";
    input.dispatchEvent(new Event("input",{bubbles:true}));
    document.querySelector("#cancel-draft").click();
  });
  await browser.readyControl("#top-manual");
  await delay(225);
  assert.equal(await browser.page(() => window.historyRace.sent),beforeCancel);

  await raceDraft("切换页面取消预览");
  const beforePage=await browser.page(() => window.historyRace.sent);
  await browser.page(() => {
    const input=document.querySelector('[name="trigger"]');
    input.value="只限周末";
    input.dispatchEvent(new Event("input",{bubbles:true}));
    document.querySelector("#nav-simulation").click();
  });
  await browser.text("#content","平行门店对比");
  await delay(225);
  assert.equal(await browser.page(() => window.historyRace.sent),beforePage);
  await browser.click("#nav-center");
  await browser.readyControl('[name="title"]');
  await browser.click("#cancel-draft");

  await raceDraft("导航后中止在途预览");
  await browser.page(() => { window.historyRace.hold=true; });
  await browser.change('[name="trigger"]',"只限周末");
  await until(() => browser.page(() => typeof window.historyRace.release==="function"),"held historical response");
  await browser.click("#nav-simulation");
  await browser.text("#content","平行门店对比");
  await browser.click("#nav-center");
  await browser.readyControl('[name="title"]');
  await browser.page(() => {window.historyRace.release();});
  await until(() => browser.page(() => window.historyRace.aborted),"aborted history response");
  assert(!(await browser.page(() => document.querySelector("#history-preview").textContent.includes("存在冲突"))));
  await browser.click("#cancel-draft");
  console.log("History preview race checks passed: immediate save, cancel, navigation, aborted stale response; confirmation delay " +
    (delayedConfirm ? "350 ms." : "0 ms."));


  await browser.send("Emulation.setDeviceMetricsOverride", {width: 1440, height: 1200, deviceScaleFactor: 1, mobile: false});
  await browser.readyControl("#region");
  await browser.change("#region", "beijing");
  await browser.readyControl("#role");
  await browser.change("#role", "regional");
  await browser.readyControl("#nav-simulation");
  await browser.click("#nav-simulation");
  await browser.readyControl("#smart-mode");
  await browser.page(() => { document.querySelector(".smart-manual").open=false; scrollTo(0,0); });
  async function smartCase(strategy,mode="replay") {
    await browser.change("#smart-mode",mode);
    await browser.readyControl("#smart-strategy");
    await browser.change("#smart-strategy",strategy);
    await browser.readyControl("#smart-run");
    await browser.click("#smart-run");
    await browser.text("#smart-result","单日经营情景");
  }

  await smartCase("PS-SMART-TRENCH@1");
  await browser.text("#smart-result","西单门店");
  await browser.text("#smart-result","合成历史天气");
  assert.equal(await browser.page(() => document.querySelectorAll(".smart-scenario").length),4);
  await browser.picture("21-smart-base.png");
  await browser.page(() => { document.querySelector(".smart-detail").open=true; document.querySelector(".smart-detail").scrollIntoView(); });
  await browser.text(".smart-detail","get_environment_history");
  await browser.picture("22-smart-evidence.png");
  await browser.page(() => {document.querySelector("#smart-analyze").scrollIntoView();});
  await browser.click("#smart-analyze");
  await browser.text(".smart-action-status","建议已完成来源核验");
  assert(await browser.page(() => document.querySelector(".smart-advice").textContent.includes("小范围试点")));
  await browser.picture("23-smart-advice.png");
  await browser.click("#smart-save");
  await browser.text(".smart-action-status","已保存智能推演");
  await browser.page(() => { document.querySelector("#smart-history").open=true; });
  const savedSmartId = await browser.page(() => document.querySelector(".smart-action-status").textContent.match(/SP-[a-f0-9]+/)[0]);
  const savedSmartEntry = '[data-smart-history="'+savedSmartId+'"]';
  await browser.readyControl(savedSmartEntry);
  await browser.click(savedSmartEntry);
  await browser.text("#smart-history-result","保存的快照");
  await browser.text("#smart-history-result","DeepSeek");
  await browser.text("#smart-history-result","待试点假设");
  await browser.change("#smart-day","2026-12-23");
  await browser.readyControl("#smart-strategy");
  await browser.change("#smart-strategy","PS-SMART-TRENCH@1");
  await browser.click("#smart-run");
  await browser.text("#smart-result","基线已售尽可用库存");
  await browser.text("#smart-result","暂缓执行");
  assert.equal(await browser.page(() => document.querySelectorAll("#smart-result .smart-scenario").length),4);
  await browser.page(() => document.querySelector("#smart-result .smart-decision").scrollIntoView());
  await browser.picture("27-smart-hold.png");
  await browser.change("#smart-day","2026-12-26");
  await browser.readyControl("#smart-strategy");

  await browser.change("#smart-strategy","PS-SMART-SUN@1");
  assert.equal(await browser.page(() => document.querySelector("#smart-result").textContent),"");
  await browser.click("#smart-run");
  await browser.text("#smart-result","少于3组");
  assert.equal(await browser.page(() => document.querySelectorAll(".smart-scenario").length),4); // 只保留历史快照中的四情景
  assert.equal(await browser.page(() => document.querySelectorAll("#smart-result .smart-scenario").length),0);
  await browser.picture("24-smart-insufficient.png");

  await browser.change("#region","east");
  await browser.readyControl("#smart-mode");
  await smartCase("PS-SMART-TRENCH@1");
  await browser.text("#smart-result","徐家汇门店");
  await browser.text("#smart-result","北京区");
  assert.equal(await browser.page(() => document.querySelectorAll("#smart-result .smart-scenario").length),4);
  await browser.page(() => scrollTo(0,0));
  await browser.picture("25-smart-transfer.png");
  await browser.change("#role","manager");
  await browser.readyControl("#smart-mode");
  await browser.change("#smart-mode","replay");
  await browser.readyControl("#smart-strategy");
  assert(!(await browser.page(() => [...document.querySelector("#smart-strategy").options].some(x => x.value==="PS-SMART-TRENCH@1"))));

  await browser.change("#region","beijing");
  await browser.readyControl("#role");
  await browser.change("#role","regional");
  await browser.readyControl("#smart-mode");
  await smartCase("PS-SMART-TRENCH@1","live");
  await browser.text("#smart-result","天气获取失败");
  assert(await browser.page(() => document.querySelector("#smart-result").textContent.includes("Open-Meteo")));

  await browser.page(() => {
    const fetchOriginal=window.fetch;
    window.fetch=async function(url,options) {
      const response=await fetchOriginal(url,options);
      if (String(url).startsWith("/api/smart/") && String(url).endsWith("/analyze")) {
        await new Promise(resolve => {window.releaseSmartAdvice=resolve;});
      }
      return response;
    };
  });
  await browser.click("#smart-analyze");
  await until(() => browser.page(() => typeof window.releaseSmartAdvice==="function"),"held smart advice");
  await browser.change("#profile-store","bj-wangjing");
  await browser.page(() => {window.releaseSmartAdvice();});
  assert.equal(await browser.page(() => document.querySelector("#smart-result").textContent),"");
  await smartCase("PS-SMART-TRENCH@1");
  await browser.text("#smart-result","望京门店");
  assert.equal(await browser.page(() => document.querySelector("#smart-result .smart-advice").textContent),"");
  await browser.send("Emulation.setDeviceMetricsOverride",{width:390,height:844,deviceScaleFactor:1,mobile:true});
  await browser.page(() => scrollTo(0,0));
  assert(await browser.page(() => document.documentElement.scrollWidth<=innerWidth),"Smart mobile horizontal overflow");
  await browser.picture("26-smart-mobile.png");
  console.log("Smart Chromium: baseline and three bands, cross-store, shared authorization, insufficient evidence, offline weather fixture, advice fixture, immutable history, stale response, mobile.");


  if (legacyPath) {
    const old = JSON.parse(readFileSync(legacyManifest,"utf8"));
    await browser.send("Emulation.setDeviceMetricsOverride",{width:1440,height:1040,deviceScaleFactor:1,mobile:false});
    for (const [region,record,screenshot] of [
      ["beijing",old.beijing_saved,"28-legacy-beijing.png"],["east",old.shanghai_saved,"29-legacy-shanghai.png"],
    ]) {
      await browser.readyControl("#region");
      await browser.change("#region",region);
      await browser.readyControl("#role");
      await browser.change("#role","regional");
      await browser.readyControl("#region");
      await browser.readyControl("#profile-store");
      await browser.change("#profile-store",record.store);
      await browser.readyControl("#smart-history");
      await browser.page(() => { document.querySelector("#smart-history").open=true; });
      const entry = '[data-smart-history="'+record.id+'"]';
      await browser.readyControl(entry);
      await browser.click(entry);
      await browser.text("#smart-history-result","经营目标为消化库存");
      if (region==="beijing") {
        await browser.text("#smart-history-result","待试点假设");
        await browser.text("#smart-history-result","建议小范围试点");
      } else {
        await browser.text("#smart-history-result","历史建议为「建议小范围试点」");
        await browser.text("#smart-history-result","暂缓执行");
        assert.equal(await browser.page(() => document.querySelector("#smart-history-result .smart-advice").textContent),"");
      }
      await browser.page(() => document.querySelector("#smart-history-result .smart-decision").scrollIntoView({block:"center"}));
      await browser.picture(screenshot);
    }
    console.log("Chromium genuine Stage 04 migration: Beijing and Shanghai history, inventory goal, original/current decision and AI visibility verified.");
  }


  async function openTrenchExperience() {
    await browser.readyControl("#tab-library");
    await browser.click("#tab-library");
    await browser.readyControl('[data-detail="PS-SMART-TRENCH"]');
    await browser.click('[data-detail="PS-SMART-TRENCH"]');
    await browser.text("#detail-title","风衣直降");
  }

  await browser.send("Emulation.setDeviceMetricsOverride",{width:1440,height:1040,deviceScaleFactor:1,mobile:false});
  await browser.readyControl("#region");
  await browser.change("#region","beijing");
  await browser.readyControl("#role");
  await browser.change("#role","manager");
  await browser.readyControl("#region");
  await browser.click("#nav-center");
  await openTrenchExperience();
  await browser.text(".pilot-reliability","暂无验证");
  await browser.click("#close-detail");

  await browser.change("#region","east");
  await browser.readyControl("#role");
  await browser.change("#role","regional");
  await browser.readyControl("#region");
  await browser.click("#nav-simulation");
  await browser.readyControl("#smart-mode");
  await browser.change("#smart-mode","replay");
  await browser.readyControl("#smart-strategy");
  await browser.change("#smart-day","2026-04-01");
  await browser.readyControl("#smart-strategy");
  await browser.change("#smart-strategy","PS-SMART-TRENCH@1");
  await browser.click("#smart-run");
  await browser.text("#smart-result","建议小范围试点");
  assert(await browser.page(() => document.querySelector("#smart-result [data-pilot-run]").disabled));
  await browser.click("#smart-save");
  await browser.text(".smart-action-status","已保存智能推演");
  await browser.readyControl("#smart-result [data-pilot-run]");
  await browser.click("#smart-result [data-pilot-run]");
  await browser.readyControl("#verified-register-form [name=start]");
  await browser.change("#verified-register-form [name=start]","2026-04-01");
  await browser.change("#verified-register-form [name=end]","2026-04-03");
  await browser.readyControl("#verified-register-form [name=control_id]");
  await browser.change("#verified-register-form [name=control_id]","ec-hubin");
  await browser.text(".pilot-control-basis","28天");
  await browser.picture("31-pilot-registration.png");
  await browser.click("#verified-register-form [type=submit]");
  await browser.text("#verified-pilot-workspace","待验证");
  await browser.click("[data-pilot-verify]");
  await browser.text("[data-verified-trial]","经营证据通过核对");
  await browser.text("[data-verified-trial]","¥2,002.00");
  await browser.page(() => {
    const part=document.querySelector(".pilot-evidence");
    part.querySelector("details").open=true;
    part.scrollIntoView({block:"center"});
  });
  await browser.picture("32-pilot-evidence.png");
  await browser.change(".pilot-review-v5 [name=state]","effective");
  await browser.change(".pilot-review-v5 [name=note]","已人工核对活动日期、成交价、退货及对照记录。");
  await browser.click(".pilot-review-v5 [type=submit]");
  await browser.text("[data-verified-trial]","建议模拟奖励 ¥100.10");
  await browser.click("[data-pilot-nominate]");
  await browser.text("[data-verified-trial]","已提名模拟奖励 ¥100.10");
  await browser.page(() => document.querySelector("[data-verified-trial]").scrollIntoView({block:"start"}));
  await browser.picture("33-pilot-nomination.png");
  const repeated=await browser.page(async()=> {
    const identifier=document.querySelector("[data-verified-trial]").dataset.verifiedTrial;
    return api("/verified-pilots/"+identifier+"/nominate",scope());
  });
  assert(repeated.duplicate);

  await browser.change("#region","beijing");
  await browser.readyControl("#role");
  await browser.change("#role","manager");
  await browser.readyControl("#region");
  await browser.text(".pilot-ranking","林乔");
  await browser.text(".pilot-ranking","¥100.10");
  await browser.page(()=>{document.querySelector(".pilot-ranking").open=true; scrollTo(0,0);});
  await browser.picture("34-pilot-ranking.png");
  await browser.click("[data-pilot-detail]");
  await browser.text("#verified-pilot-dialog","¥2,002.00");
  assert(!(await browser.page(()=>document.querySelector("#verified-pilot-dialog").textContent.includes("经营数据及计算依据"))));
  await browser.click("#verified-pilot-dialog [data-close]");
  await browser.click("#nav-center");
  await openTrenchExperience();
  await browser.text(".pilot-reliability","有效率 100%");
  await browser.page(()=>{const section=document.querySelector(".pilot-reliability"); section.open=true;section.scrollIntoView();});
  await browser.picture("35-pilot-reliability.png");
  await browser.send("Emulation.setDeviceMetricsOverride",{width:390,height:844,deviceScaleFactor:1,mobile:true});
  assert(await browser.page(()=>document.documentElement.scrollWidth<=innerWidth),"Verified pilot mobile horizontal overflow");
  await browser.click("#close-detail");
  console.log("Verified pilot Chromium: experience, smart replay, save, register, validation, review, reward, cross-region ranking, reliability.");
  const expectedAnalysisFailure = !businessLive && !live;
  const analysisErrors = browser.httpErrors.filter(response => new URL(response.url).pathname === "/api/operations/analyze");
  assert.equal(analysisErrors.length, Number(expectedAnalysisFailure || !businessStatus.passed));
  if (expectedAnalysisFailure) assert.equal(analysisErrors[0].status, 502);
  assert.deepEqual(browser.errors.filter(message => !analysisErrors.some(response =>
    message.startsWith("Failed to load resource: the server responded with a status of " + response.status)
      && message.endsWith("(" + response.url + ")"))), []);
  assert(!/ERROR:|Traceback/.test(serverLog), serverLog);
  assert.deepEqual(browser.httpErrors.filter(response => !analysisErrors.includes(response))
    .map(response => [new URL(response.url).pathname.endsWith("/confirm"), response.status]),
    Array.from({length:live ? 3 : 4}, () => [true, 422]));
  console.log("Chromium E2E: experience, region gate, negative/excluded matching, exploration, three stores, stock cap, slider, history, pilot, duplicate nomination, six profiles, periods, grounding rejection, four history states, product binding, sharing withdrawal, console and mobile.");
  if (businessLive && !businessStatus.passed) throw new Error("Online DeepSeek validation failed: " + businessStatus.text);
  console.log(businessLive ? "Business analysis (online): PASS, saved, read from history and cleared on change."
    : "Business analysis (test double): PASS, including expected 502 and chart fallback.");
} catch (error) {
  console.error(error);
  if (browser?.errors.length) console.error(browser.errors);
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

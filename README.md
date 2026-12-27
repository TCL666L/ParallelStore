
# 平行门店（ParallelStore）

平行门店是一个基于大语言模型的门店经营经验提取、区域策略共享与多情景经营推演系统。店长可以将日常经营做法整理成带有原文依据的可复用经验，区域经理可以据此比较定价策略并跟踪试点结果。

## 核心功能

- **AI 经验中心**：多轮访谈、经验卡片提取、原文核验、人工确认及历史版本。也支持手工录入。
- **平行门店**：按区域与商品匹配策略，对比原价、单件折扣和单件固定降价。在相同库存和成本下对比销量、销售额与商品毛利润，查看敏感性曲线和历史模拟。
- **贡献与激励**：记录策略采用、试点结果及人工复核。符合条件的有效试点可进入奖励候选。

## 技术栈与架构

前端使用 HTML、CSS 和原生 JavaScript，后端使用 Python、FastAPI、Uvicorn 与 Pydantic。SQLite 保存经验、模拟及试点。DeepSeek 用于可选的访谈提取和经营建议。测试使用 Pytest 与 Chromium。

~~~mermaid
flowchart LR
    UI["浏览器 · 经验、推演与试点"] <-->|"HTTP / JSON"| API["FastAPI · 数据校验与业务规则"]
    API <--> DB[("SQLite · 版本与快照")]
    API --> Calc["Python · 确定性经营计算"]
    API <--> AI["DeepSeek · 可选访谈与试点建议"]
~~~

## 业务流程

1. 店长手工录入或经 AI 访谈整理经营经验，核对依据并确认入库。
2. 区域达到贡献门店与有效策略门槛后，在相同的初始参数下比较多个经营情景。
3. 区域经理保存模拟，可选取其中的策略登记试点。系统保留经验来源、版本与当时的模拟快照。
4. 人工核对试点与成本后，符合条件的有效贡献可以提名。

## 项目结构

~~~text
backend/       API、经营计算、经验校验、数据库建表与演示数据
frontend/      页面、样式和浏览器端交互
tests/         自动化测试
scripts/       Chromium 回归与可选 DeepSeek 检查
requirements.txt
start.ps1
.env.example
.gitignore
README.md
~~~

## 安装与启动

需要 Python 3.8 或更高版本。Windows 一键启动需要 PowerShell。Chromium 回归需要 Node.js 22 或更高版本及 Chromium、Chrome 或 Edge。

在项目根目录安装依赖并启动。

~~~powershell
python -m pip install -r requirements.txt
powershell -NoProfile -ExecutionPolicy Bypass -File .\start.ps1
~~~

打开 [http://127.0.0.1:8010](http://127.0.0.1:8010)。首次启动会在 data/ 自动初始化 SQLite 和虚构演示数据。重复启动会保留已有数据。若使用其他平台，可分别运行以下命令。

~~~sh
python -m backend.seed
python -m uvicorn backend.app:app --host 127.0.0.1 --port 8010
~~~

## 配置 DeepSeek（可选）

可在启动服务前设置环境变量，也可将 .env.example 复制为本地 .env 后填写。配置只由后端读取。

| 变量 | 用途 |
| --- | --- |
| DEEPSEEK_API_KEY | 本地填写的 API 密钥 |
| DEEPSEEK_BASE_URL | API 地址，默认 https://api.deepseek.com |
| DEEPSEEK_MODEL | 模型名称，默认 deepseek-flash |
| DEEPSEEK_TRUST_ENV | 默认 true，允许 HTTP 客户端使用系统代理配置 |

没有 API 密钥时，可以使用手工录入、经验管理、经营推演及贡献管理。

## 自动化测试

在项目根目录运行。默认测试使用临时数据库和模型测试替身，无需 API 密钥。

~~~sh
python -m pytest -q -p no:cacheprovider
node scripts/browser-check.mjs
~~~

可通过 CHROME_PATH 指定浏览器可执行文件。设置 DeepSeek 配置后，可按需运行 python -m scripts.deepseek_check --case complete 检查真实访谈提取，或运行 node scripts/browser-check.mjs --business-live 检查真实经营分析。这两种可选检查会调用 DeepSeek。

## 项目局限

当前门店、角色及经营数据均为虚构演示数据。销量变化率由使用者手工设定，推演采用确定性计算，仅覆盖单件统一折扣和单件固定降价，以及商品毛利润口径。结果用于比较假设情景。试点效果、复杂促销及贡献复核仍需人工核对。演示角色用于本地体验，正式部署需配置身份认证和访问控制。

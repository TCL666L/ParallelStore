# 平行门店 · ParallelStore

**一家店的促销经验，换到另一家店还划算吗？**

平行门店是一个面向服装连锁零售的决策演示工作台。AI 经验中心支持多轮访谈、原文核验、人工确认和版本追溯；平行门店支持目标门店画像、实时天气、跨店策略适配和历史对照推演；贡献与激励登记跨店试点，验证经营效果，记录人工复核、奖励建议与提名，并更新版本可靠性。

经营台账与奖励均为模拟数据。历史对照用于估算可能的变化，不能证明真实因果效果。

## 安装与启动

使用现有 Python 3.8 或更高版本及 Windows PowerShell。在项目目录运行：

~~~powershell
python -m pip install -r requirements.txt
powershell -NoProfile -ExecutionPolicy Bypass -File .\start.ps1
~~~

默认访问 [http://127.0.0.1:8010](http://127.0.0.1:8010)。脚本检查依赖与端口。首次升级旧库时，先验证 SQLite 并在同目录的 backups/ 生成迁移前备份。默认数据库是 data/parallelstore.sqlite3。可通过 PARALLELSTORE_DB 指定另一个 SQLite 文件。

## 使用

- 在「平行门店」选择目标门店、策略和推演日。实时查询使用 Open-Meteo；历史回放使用已存合成天气，经营数据截止推演日前一天。可用北京西单店、华东徐家汇店分别回放北京授权的风衣直降经验，也可选防晒服九折查看证据不足的提示。
- 查看近 7、30、90、365 天画像。打开「自定义假设推演」可运行已有对照工具，销量变化率由使用者填写。智能推演单独保存，保留当时天气、经验版本、活动与对照样本。
- 在「AI 经验中心」可访谈或手工录入。补全标准商品和执行日期后可确认关联同门店的历史样本，保存后仍为待验证。
- 店长可为当前版本单独授权。新版本默认收回当前共享展示，历史授权仍可按截止日查阅。区域经理可在经验库检索外区授权摘要。
- 区域经理从具备试点资格的已保存智能推演登记，也可在手动推演历史选择匹配策略。结束后读取两店台账，生成可追溯证据，再人工复核。旧版手工试点和提名独立留档。
- 校验对照后，只有跨店执行、人工认定有效、额外成本明确且参考净增量为正的试点可提名金额奖励。默认演示规则为参考净增量的 5%，单次上限 500 元，可使用 PARALLELSTORE_PILOT_REWARD_RATE_BP 和 PARALLELSTORE_PILOT_REWARD_CAP_CENTS 配置。合成数据对应模拟奖励。 试点日期按北京时间，事前采用凭据需在试点开始日前登记。补录历史可核算观察结果。只有完整覆盖已结束活动、成本可核实、采用归属唯一并人工复核有效的试点可提名。部分活动无法可靠分摊成本。

## 数据与计算

首次启动以固定样本初始化 365 天演示经营窗口，便于复算试点。固定随机种子及截止日可复现结果。启动时，内置合成演示库按北京时间补齐至昨天，只追加缺失日期。续期前备份，沿用上一日的期末库存，不生成新营销活动。长时间常驻时可独立执行 python -m scripts.refresh_demo 补齐数据。以下命令使用独立文件重建固定窗口：

~~~powershell
$env:PARALLELSTORE_DB = Join-Path $env:TEMP 'parallelstore-demo.sqlite3'
python -m backend.enterprise_seed --as-of 2026-12-26
Remove-Item Env:PARALLELSTORE_DB
~~~

经营、库存、门店画像、活动及回放天气均为合成演示数据。实时天气由 Open-Meteo 提供，时间和坐标来源可查。网络异常时优先使用带时间的缓存，无缓存则显示天气不可用。日期与星期由日历计算，2025–2027 年的假期及补班采用已发布安排。其他年份会标记假期未核实。

销售额按净销量乘实际成交价，商品毛利润扣除净销量对应货品成本。退货视作当日退回可售库存。客流、成交人数只有门店日级记录。转化率按总成交人数除以总客流，客单价按净销售额除以总成交人数。活动费用独立记录。天气、日期类型及活动期间差异均为描述性统计。

历史关联分为执行记录匹配、仅同期经营记录、存在冲突和无历史记录。选定商品须由卡片中的商品或动作明确支持。已执行活动、实际成交价和可核验条件吻合的单项策略可作为后续估计候选，经营效果仍待验证。可将可关联的冲突或同期数据保留为参考。假设推演仍按原有工作台规则运行。

智能推演先判断必要条件，再独立报告适配分、覆盖率和历史证据。正常历史相似日的中位数用于基线。同组同期的执行与未执行门店分别比较活动前后日均净销量，取相对变化之差，按相似度加权汇总 P25、P50、P75。相似度只用于适配与样本加权。三个分位是合成历史样本的经验分布，样本不足或条件无法核实时仅显示诊断。单日额外成本未知时不计算扣除成本后的增量贡献。结果保留三种情景和建议依据。按利润、库存或销售额目标分别比较基准收益及保守情景风险，客流增量需要单独的证据。

历史接口见运行服务的 /docs。门店端点支持 profile，以及 history/store、product、inventory、marketing、environment。可传 start、end 和 as_of，库存查询须提供 day。策略版本可通过 strategy-history 查询。外区共享通过受演示角色约束的 shared-strategies 查询。回放按推演日计算区域开放条件，并独立核验当前授权。跨区推演与模型调用只使用公开字段和经核验的条件状态。

根据试点前最多 28 天的匹配正常营业日和同期未促销对照，使用对照自然变化调整不执行策略的销量基线。增量销售额和毛利润按实际净销量、售价、成本和反事实差额计算。复核与首次提名会重新核对证据。变动后可重新验证，保留原验证和复核记录。历史可靠性按经验版本归属，有效率为有效数除以有效与无效之和，回放只使用该日以前完成的复核。

## DeepSeek 与测试

使用 .env.example 创建本地 .env，或设置同名后端环境变量。没有密钥时仍可使用手工录入、画像、推演与试点。常规测试使用独立临时数据库及模型替身。

~~~powershell
python -m pytest -q -p no:cacheprovider
node scripts/browser-check.mjs
python -m scripts.enterprise_check statistics --output review/enterprise-statistics-local.json
python -m scripts.smart_check
python -m scripts.pilot_check
~~~

Chromium 验收需要 Node.js 22 或更高版本及 Chromium、Chrome 或 Edge。可用 CHROME_PATH 指定浏览器。配置 DeepSeek 后，可运行 python -m scripts.enterprise_check live-interview --output review/deepseek-local.json；该可选命令会发出真实请求。记录仅包含虚构输入和脱敏响应。历史证据完整流程可用 python -m scripts.evidence_check --output review/deepseek-history-local.json 验收，包含一次有界在线访谈和固定冲突案例。

要验证线上集成，可运行 python -m scripts.smart_check --weather，以及 python -m scripts.smart_check --deepseek-config .。第二条命令使用本地配置发出一次真实建议请求，并在独立临时库验证保存和读回。

门店身份为本地演示。生产部署需要独立认证及权限管理。智能推演支持单件折扣及固定降价，历史对照用于描述性估计，当前规则未经真实经营数据校准。

使用随附的虚构访谈样本，可通过 python -m scripts.evidence_check --replay tests/fixtures/interview-replay.json --output review/local-replay.json 回放。该模式使用独立临时库并执行反向测试，无在线请求。

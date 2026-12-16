# news-daily — 每天把「整个世界 + AI 研究前沿」拉成一份中文简报

一个只用 **Python 标准库 + requests + beautifulsoup4** 的每日资讯聚合器：不配置任何 API key，不依赖付费服务，
跑一遍（约 1–2 分钟）就能拿到一份 `daily.md`，覆盖：

| 区块 | 来源 | 内容 |
|---|---|---|
| 🔥 今日热点雷达 | Google News RSS（中/英，`when:3d` 关键词）+ HN Algolia + 跨源实体聚类 | 没进任何榜单的热点也能召回（例：2026-12-13「孙俊涵彻底解决 JEPA」） |
| 🐦 X 原帖追踪 | x.com 访客页 JSON + fxtwitter + Google News `site:x.com` | 直接拿到事件当事人的原始帖文、点赞/浏览和回复串 |
| 🤖 AI 研究雷达 | alphaXiv 热榜、HF Daily Papers 100 按赞、HF 趋势模型/数据集/Space、arXiv 11 类 RSS、GitHub trending 日/周 + 7 天新建/30 天新星、HN、14 个实验室博客 | paper / GitHub / 模型 / 实验室一个不漏 |
| 📚 arXiv 全量库 | arXiv Atom API 按**提交日**全分类抓取 → SQLite + OpenAlex 引用 | 每日提交量、14 主题脉搏（最新提交日 vs 前 7 日均）、近 3 天高信号论文、窗口被引最高（可选，见下） |
| 🐙 GitHub 全站雷达 | GitHub Trending 全语言日/周榜 + 14 个语言日榜 + 中/英文圈 + Trending Developers + Search API（近 1 天新建 / 近 7 天 ★>20 / 近 30 天 ★>100 / ★>5000 今日有推送）+ 热门仓库 releases.atom | 全语言所有仓库：今日新增★、24h star 变化、新仓库、大仓库更新、新版本 release |
| 📧 Gmail 订阅邮件雷达（只读） | 本机 gmail-mcp OAuth（`~/.gmail-mcp`）→ Gmail API 只读 GET | 白名单订阅/论文提醒发件人（Semantic Scholar、TLDR、Import AI、HF、arXiv、Substack…）的邮件标题/摘要/链接；**只读、绝不发信/建草稿/改标签**，私人邮件/验证码/账单不入报告 |
| 🌍 世界雷达 | Google News 8 大主题 × 多语种 + 71 家国际媒体 RSS + Google Trends 48 国/地区 + USGS | 时政/财经/体育/娱乐/科学/健康/科技/灾难，不只 AI |
| 📊 热榜关键词加权命中 | NewsNow 公共 API 25 个平台（抖音/财联社/雪球/虎扑/掘金/…）+ TrendRadar 权重公式 | 热榜上真正和你话题相关的条目 |
| 原有分区 | 26 个固定源（HN、GitHub、Lobsters、V2EX、IT之家、量子位、36氪、华尔街见闻、微博、BBC、Reuters、中文热榜聚合等） | 保留原样 |

## 目录结构

```
├── daily_brief.py          # 抓取入口：调 skill 的 fetch_news.py → newsnow_hot → hot_radar → x_watch → world_radar → ai_radar → cluster → status.json
├── render_daily.py         # 渲染中文 daily.md（译文优先按 URL 查 zh_by_url.json，其次原文标题 zh.json）
├── translate_items.py      # 英文源条目按 URL 并行翻译成中文（OpenAI 兼容端点，本地 translate_local.json 或 env NEWS_TRANSLATE_BASE）→ zh_by_url.json
├── hot_radar.py topics.json        # 关键词雷达 + 话题表（7 个话题：queries / match / entities）
├── cluster.py              # 跨源实体聚类（标题匹配，Jaccard≥0.5，≥2 发布方上榜）
├── newsnow_hot.py          # NewsNow 公共 API 25 个热榜平台 + calculate_news_weight 加权命中
├── x_watch.py x_watch.json # X 原帖 / 回复串追踪（x.com 访客页内嵌 JSON + fxtwitter + Google News）
├── world_radar.py          # 全领域世界雷达（Google News 8 主题×多语种 + 71 媒体 RSS + Google Trends 48 geo + USGS）
├── ai_radar.py             # AI 研究雷达（alphaXiv / HF / arXiv RSS / GitHub / HN / 实验室博客）
├── arxiv_harvest.py        # arXiv 全量按提交日落 SQLite（含 OpenAlex 引用），CLI：--date/--days/--since --until/--update-cites/--stats
├── arxiv_report.py         # 从 SQLite 产出「有效信息」：每日量、14 主题脉搏、高信号论文、被引最高
├── github_radar.py         # GitHub 全站雷达（全语言 trending / 新仓库 / 更新 / releases / developers）
├── gmail_news.py           # Gmail 只读订阅邮件雷达（GET only；allowlist 发件人；凭据 ~/.gmail-mcp 或 env GMAIL_MCP_DIR；本地可选 gmail_news.config.json）
├── skill/news-aggregator-skill/    # 内置（打了补丁的）上游 skill：github.com/cclank/news-aggregator-skill (MIT)
├── publish_daily.py        # 把当天的 daily.md + arxiv_report.md + summary.json 发布到本仓库 reports/<date>/ 并 push（render_daily.py 末尾自动调用）
├── remote/run_news_daily.sh        # Linux/macOS 一键脚本（含 arXiv 每日增量 + 发布）
├── reports/<YYYY-MM-DD>/           # 每日简报存档（本仓库每天更新）：daily.md、arxiv_report.md、summary.json、meta.json
└── examples/2026-12-16/            # 一份真实产出示例：daily.md / arxiv_report.md / jepa_solved_analysis.md / postmortem-jepa.md
```

## Gmail 只读订阅源（gmail_news.py，可选）

- 复用本机 gmail-mcp 的 OAuth 凭据：`~/.gmail-mcp/credentials.json`（access/refresh token）+ `gcp-oauth.keys.json`；可用 env `GMAIL_MCP_DIR` 指定目录。没有凭据时该区块自动跳过（不影响其它源）。
- **只读**：只发 HTTP GET（`users/me/profile`、`messages.list`、`messages.get`），代码里没有任何发信/草稿/改标签/删除的调用路径；唯一 POST 是 OAuth token 刷新。
- **只收录白名单**：Semantic Scholar、TLDR、Import AI、The Batch、deeplearning.ai、Hugging Face、arXiv、Papers with Code、Substack、beehiiv、Ghost、Bens Bites、The Rundown 等订阅/论文提醒域名；私人邮件、验证码、账单、交易提醒一律过滤，不入报告。可在本地 `gmail_news.config.json` 增删 `include_domains` / `redact_senders` / `window_days`。
- 拉到的邮件正文缓存在本地 `history/gmail_cache.json`（不入库、不发布）；报告里只出现标题、摘要、去跟踪参数的链接。token 与邮箱地址从不写进日志或报告。

## 每日简报存档（reports/）

本仓库每天更新一次：`reports/<YYYY-MM-DD>/` 下保存当天的中文简报全文 `daily.md`（约 1500 行）、arXiv 全量摘要 `arxiv_report.md`、统计 `summary.json` 与 `meta.json`（文件 sha256）。
它由 `publish_daily.py` 生成并 push：

```bash
python publish_daily.py --date 2026-12-16            # 发布指定日期并 push
python publish_daily.py --date 2026-12-16 --dry-run  # 只看会改什么
```

`render_daily.py --date <d>` 写完 `daily.md` 后会自动调用它（仓库 clone 位于 `<news-daily>/repo` 时）；`remote/run_news_daily.sh` 末尾同理。
自己部署时如果没有 `repo/` clone，可以 `git clone https://github.com/Jason-fan20/news-daily repo` 放在脚本同目录，或直接跳过（发布失败不影响简报生成）。

## 快速开始

依赖：Python 3.9+、`requests`、`beautifulsoup4`；可选 `huggingface_hub`（只用于下载 SADL 等外部权重，本仓库不需要）。

```bash
pip install requests beautifulsoup4
python daily_brief.py --limit 10          # 抓取（约 40–90 秒）→ reports/<日期>/raw.json 等
python render_daily.py --date 2026-12-16  # 渲染 reports/<日期>/daily.md
```

- `daily_brief.py --sources hackernews,arxiv --limit 5` 只抓指定源；`--date YYYY-MM-DD` 指定日期目录。
- 找不到 `~/.claude/skills/news-aggregator-skill` 时会自动用仓库内 `skill/news-aggregator-skill/scripts/fetch_news.py`（内置版已含 36氪 RSS、华尔街见闻镜像、IT之家/量子位/知乎热榜补丁与旧 bs4 兼容）。
- Linux/macOS：`bash remote/run_news_daily.sh --render`（或 `NEWS_DAILY_HOME=/path bash remote/run_news_daily.sh`）。

### arXiv 全量库（可选，需要几分钟到半小时）

```bash
python arxiv_harvest.py --date 2026-12-15                      # 单日全分类（约 800–2000 篇）
python arxiv_harvest.py --since 2026-11-16 --until 2026-12-15  # 30 天回填 → data/arxiv.db（~45k 篇，96 MB）
python arxiv_harvest.py --update-cites --cites-days 30         # OpenAlex 引用数
python arxiv_report.py --days 30 --top 25 --out reports/2026-12-16/arxiv_report.md
```

- Atom API：`export.arxiv.org/api/query?search_query=submittedDate:[YYYYMMDD0000+TO+YYYYMMDD2359]&start=S&max_results=200&sortBy=submittedDate&sortOrder=ascending`，单日总数 >2000 时自动切成 4 个 6 小时窗口；upsert 幂等，重复跑只更新。
- OpenAlex 引用：arXiv source `S4306400194`；2026-12-16 起 cursor 翻页需要 API key（401），所以改用 `page=` 翻页 + `sort=cited_by_count:desc`（`cited_by_count:>1` 全量 + `>0` top200）。
- `arxiv_report.py` 的主题脉搏锚定 DB 里**最新的提交日**（不是系统日期），对比前 7 天日均；14 个主题正则表在 `TOPICS` 里，可自行改。

## 设计要点 / 踩过的坑

1. **固定榜单 top-N 一定漏热点**：2026-12-16 早报 182 条里对「孙俊涵彻底解决 JEPA」0 命中，而 Google News `JEPA when:3d` 中英文有 19 条、6+ 家媒体。→ `hot_radar.py` + `cluster.py`（复盘见 `examples/2026-12-16/postmortem-jepa.md`）。
2. **只有 AI 话题就是偏食**：修复前 AI/科技 367 条 vs 体育 3 条 → `world_radar.py` 用 8 主题 × 多语种轮询交错 + 71 家媒体 + 48 个地区 Trends。
3. **HN Algolia 的 `OR` 是 AND 语义** → `ai_radar.py` 按关键词逐个查再合并；GitHub Search API 未认证 10 次/分 → 3 个查询串行 + 403 等 14s×N 重试。
4. **NewsNow 在不同网络下 UA 要求不同**（云 IP 用完整 Chrome UA 会被 CF 403，`Mozilla/5.0` 可以）→ `newsnow_hot.py` 用 `Mozilla/5.0`。
5. **Google News / Trends 429 限流** → Google News 重试 1 次；Trends 并发压到 4 + 3 次重试。
6. **alphaXiv feed 必须带 `interval` 参数**（如 `interval=7 Days`），否则 400；`sort` 可选 Hot/GitHub/Likes/Views/Comments/Recent。
7. **arXiv RSS 只有最新公告日**（`announce_type=new`），全量历史靠 Atom API 的 `submittedDate`（见上）。
8. **OpenAlex**：2026-12-16 起 cursor 翻页 401，`page=` 翻页免 key 可用。
9. **x.com 访客页**内嵌 `tweet_results` JSON（需 unescape `\"`）；转发/他人帖子也会出现在页面里 → `x_watch.py` 按作者过滤；fxtwitter `/2/conversation/<id>` 拿回复串。
10. **GitHub 提速（2026-12-16）**：Search API 未认证 10 次/分；**有 token（env `GITHUB_TOKEN`/`GH_TOKEN`，或本机 `gh auth token` 成功）→ 鉴权 API（30 次/分）4 个查询并行，全量 fetch_all 5–6s（search ~2s）**；无 token → 免 API 网页搜索 `github.com/search` 内嵌 JSON（`blackbirdSearchRoute.results`，10 条/页）并发作为快路径，失败才回退 API。注意 `github.com/search` 突发限流很凶（约 5 个并发请求后 HTTP 429，`Retry-After: 3600`），所以限并发 + 重试 + 回退。Trending HTML 页可并发（14 个语言页 + 周榜 + 中英文圈 + developers 全并发）；releases / commits 走 `github.com/<repo>/releases.atom` / `commits/<branch>.atom`，不占 API 配额；GitHubTrendingRSS（`mshibanami.github.io/GitHubTrendingRSS/{daily,weekly,monthly}/{all,<lang>}.xml`）是静态 CDN 的 trending 备源（6 个 feed 并发 0.8s）。
12. **Gmail API 有 per-user query-cost 配额**（本项目用过「Units per minute per user」403）：`gmail_news.py` 只发 1 次 `messages.list`（`maxResults=40`）+ 顺序 `messages.get` 最多 25 封、间隔 0.25s、本地 cache 增量、403/429 退避 20s×2 后放弃本轮。另：只读 GET、只收白名单发件人；私人邮件/验证码/账单/交易永不进报告。
13. **译文别按位置存**：`zh.json` 的 `<source>#<index>` 键在重跑 `daily_brief.py` 后必然错位（各源排序会变，实测同位置 URL 重合可低至 0/10）→ `translate_items.py` 写 URL 键 `zh_by_url.json`，`render_daily.py` 优先按 URL 查。
11. **某些校园网 / 受限网络**：HN 全族被 Infoblox DNS 拦截（返回 0，不崩）；`hot_radar.py` 对非 JSON 响应当 blocked 处理。

## 参考与致谢（开源轮子）

| 项目 | 用途 |
|---|---|
| [cclank/news-aggregator-skill](https://github.com/cclank/news-aggregator-skill) (MIT) | 44+ 源抓取本体（已 vendor 到 `skill/`，带补丁） |
| [TrendRadar](https://github.com/sansan0/TrendRadar) | `calculate_news_weight` 热榜权重公式（排名 0.6 + 频次 0.3 + 高位 0.1） |
| [NewsNow](https://github.com/ourongxing/newsnow) 公共 API | 25 个热榜平台 |
| alphaXiv / HuggingFace Daily Papers / arXiv / GitHub / Hacker News Algolia / OpenAlex / Google News RSS / Google Trends RSS / USGS | 公开数据源 |

## 许可

本仓库代码 MIT。`skill/news-aggregator-skill/` 为上游 MIT 项目的修改副本（补丁见 `fetch_news.py` 中 `LOCAL PATCH` 注释），其 README 与 SKILL.md 保留原样。
`examples/` 里的内容来自 2026-12-16 的一次真实抓取，仅作示例；新闻与论文版权归原作者/发布方。

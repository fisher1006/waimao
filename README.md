# 公开企业线索 Demo

一个本地运行的小型 AI 辅助 B2B 线索采集 demo：AI 规划搜索词、评估公开网页中的产品/出口信号，程序通过公开网页搜索和网页抓取发现企业，提取公司公开业务邮箱/电话，并保存来源证据到 Excel。

## 启动

需要 Python 3.11+。本 demo 不读取现有 Excel 名单。

1. 安装 Python 依赖：`python3 -m pip install -r requirements.txt`
2. 复制 `.env.example` 为 `.env`。本地 CRM 默认用 SQLite (`./data/waimao.sqlite3`)；首次运行会创建本地管理员。
3. 本地端到端流程验证默认用 `LOCAL_AGENT_MODE=mock`，无需搜索 Key 或 AI Key。mock 生成的 `.example` 线索是测试数据，不是公网公司。
4. 启动：`PORT=8767 python3 app.py`，浏览器打开 `http://127.0.0.1:8767`。默认本地管理员账号为 `admin@example.com` / `ChangeMe123!`，首次登录前请在 `.env` 更换密码。员工账号不要求邮箱格式，密码至少 6 位。
5. 真正使用公开网页 AI 采集时，设置 `LOCAL_AGENT_MODE=live`、`BRAVE_SEARCH_API_KEY`、`OPENAI_API_KEY` 和 `OPENAI_MODEL`。AI 调用由 GitHub 上的 LiteLLM Python SDK 统一封装；如使用 OpenAI-compatible 代理，可额外设置 `OPENAI_BASE_URL`，例如 `https://your-proxy.example.com/v1`。
6. Excel 导出使用 Python 标准库生成 `.xlsx`，不需要 Node.js 或额外的导出运行时。

部署到 Railway 并使用 Supabase 时，将 `CRM_DATABASE` 设置为 `supabase`，并配置 `SUPABASE_URL`、`SUPABASE_SECRET_KEY`、`SUPABASE_ADMIN_USERNAME` 和 `SUPABASE_ADMIN_PASSWORD`。CRM 不使用 Supabase Auth，也不要求员工或管理员邮箱；Supabase 只作为数据库，账号、密码哈希、角色和会话都保存在独立的 `waimao` schema 中。`SUPABASE_SECRET_KEY` 只放在 Railway 后端，严禁放入前端。

旧版单次搜索页在没有搜索 API Key 时，可在“公开网页 URL”框中粘贴最多 10 个公开网页；该模式仍会通过 LiteLLM 调用 AI 分析网页。CRM 的本地 mock 任务则完全离线运行。

## AI SDK

本项目使用 [LiteLLM](https://github.com/BerriAI/litellm) 的 Python SDK 作为统一 AI 调用层。LiteLLM 支持 OpenAI、Anthropic、Gemini 等多家模型和 OpenAI-compatible 地址，业务代码只保留统一的 Chat Completions 调用。当前默认使用 OpenAI API Key，不读取 CC Switch 或 Codex 配置。

## 采集边界

- 搜索结果只用于发现候选网站。进入 Excel 的每个线索都附企业网页来源和经程序逐字核验的网页引用；AI 不提取或生成联系方式，电话或邮箱只从页面明确公开展示的业务联系方式中提取。
- AI 只接收候选网页中最多 1,200 个字符的证据摘录。该内容会发往当前配置的模型服务；请遵守公司对外部 AI 服务的数据规定。
- 不处理登录后页面、验证码页面、个人社交账号、个人手机号库或金融活动信息；不绕过访问控制。遵守网站 robots.txt、限速及搜索服务条款。
- 评分是候选排序，不代表企业真实发货量或已经确认的物流需求。电销前应人工核实公司、联系方式、来源及联系适用性。
- 采集页面限制在每个企业官网最多 2 页，页面体积不超过 1 MB，搜索结果最多 10 个，按域名去重。

## 任务统计

运行记录分别展示累计搜索结果、成功读取网页、AI 符合条件、具有公开联系方式的可入库候选、已存在域名和真正新增入库的数量。搜索与筛选统计按轮次累计，可能包含重复候选；已存在和历史线索不计入本次新增。连续 3 轮没有新增后任务停止，并显示累计统计和停止原因；可通过 `CRM_MAX_EMPTY_ROUNDS` 调整阈值。

升级已有 Supabase 数据库时，请执行新增的任务统计迁移后再部署后端。

## 验证

运行单元测试及本地 CRM HTTP 端到端流程：`python3 -m unittest discover -s tests -v`

# 外贸线索采集与 CRM

公司内部使用的公开信息线索系统：持续从公开网页发现中国外贸/进出口企业，提取企业名称和公开业务电话，做相关性判断、同行排除、电话格式校验和去重，存入 Supabase，供电销团队查看、导出和回填。

线上部署在 Railway，数据库使用 Supabase Postgres（`waimao` schema），GitHub push 自动部署。

## 架构

```
任务（关键词/地区/每日上限/开关）
        │
        ▼
查询前沿 crawl_queries（AI 生成，按关键词+地区共享，全局去重）
        │
        ▼
Brave 搜索 → 抓取公开网页 → 规则提取 + AI 复核
        │
        ▼
电话校验 / 同行排除 / 电话+域名去重
        │
        ▼
Supabase（waimao schema） → CRM 查看 / 导出 / 回填
```

- **任务即频道**：一个任务对应一个关键词和地区，设置每日上限与是否自动运行；不同任务可以并行采集不同关键词。
- **查询前沿**：同一个关键词的多次任务共享同一个查询池，查询全局唯一，不会因为重复建任务而重复搜索；AI 根据已用查询生成新的搜索词，低产查询自动淘汰。
- **AI 的边界**：AI 负责规划搜索词、判断页面是否为企业官网、提取企业名和相关性；电话和邮箱只从页面原文用正则提取，AI 不生成联系方式。
- **去重**：企业电话标准化后去重，官网域名去重；已抓取域名跨任务、跨天记录，避免重复抓取。

## 环境变量

| 变量 | 必填 | 说明 |
| --- | --- | --- |
| `SUPABASE_DB_URL` | 是（线上） | Supabase Postgres 连接串；未配置时本地回退 SQLite |
| `BRAVE_SEARCH_API_KEY` | 是 | Brave Web Search |
| `OPENAI_API_KEY` / `OPENAI_BASE_URL` / `OPENAI_MODEL` | 是 | OpenAI-compatible 接口，用于查询规划和页面复核 |
| `ADMIN_USERNAME` / `ADMIN_PASSWORD` | 是 | 首次启动创建的管理员 |
| `LOCAL_AGENT_MODE` | 是 | `live` 真实采集；`mock` 仅测试 |
| `AI_ENABLED` | 否 | 默认 `1`；设为 `0` 则只用规则 |
| `AI_MAX_CALLS_PER_RUN` | 否 | 单次任务 AI 调用上限，默认 80 |
| `CRM_QUERIES_PER_ROUND` | 否 | 每轮搜索词数量，默认 6 |
| `CRM_CANDIDATES_PER_ROUND` | 否 | 每轮最多处理候选站点，默认 80 |
| `CRM_FETCH_CONCURRENCY` / `CRM_FETCH_TIMEOUT` | 否 | 抓取并发和超时 |
| `CRM_MAX_ROUNDS` / `CRM_MAX_EMPTY_ROUNDS` / `CRM_MAX_FETCHES_PER_RUN` | 否 | 单次运行上限 |
| `CRM_AUTO_RETRY_MINUTES` | 否 | 当天未达标的自动重试间隔，默认 30 |

## 本地运行

```bash
python3 -m pip install -r requirements.txt
cp .env.example .env   # 填 Key
python3 app.py         # 默认 http://127.0.0.1:8766
```

不配 `SUPABASE_DB_URL` 时使用本地 SQLite，便于测试；线上必须配置 Supabase。

## Railway 部署

1. Railway 项目已连接 GitHub，push 到 `main` 自动部署。
2. 配置上面的环境变量（尤其 `SUPABASE_DB_URL`、Brave、OpenAI、管理员密码）。
3. 应用启动时自动在 `waimao` schema 建表；健康检查 `/healthz`。

## CRM 功能

- 管理员：创建任务、启动/取消、查看运行记录、管理员工。
- 员工：查看全部线索、按条件筛选、导出 CSV/XLSX、编辑当前电销结果、导入回填模板。
- 电销结果：未接通、号码无效、无需求、有需求、待跟进、已成交、自定义结果。
- 导出模板带稳定线索 ID，导入只更新原线索，不重复创建。

## 验证

```bash
python3 -m unittest discover -s tests -v
```

## 边界

- 只读取公开网页，遵守 robots、限速和网站条款；不登录、不绕过验证码。
- 公开信息显示企业主营或提供国际物流、货代、报关、供应链服务的，直接排除。
- 电话只做格式校验，不做拨通验证；有效性由电销回填确认。
- 公开个人手机号的使用需公司合规确认。

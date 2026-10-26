-- PostgREST 必须暴露独立的 waimao schema，后端才能通过 Supabase Data API 访问。
-- 保留 Supabase 默认 schema，并追加 CRM 专用 schema。
alter role authenticator set pgrst.db_schemas = 'public, storage, graphql_public, waimao';
notify pgrst, 'reload config';

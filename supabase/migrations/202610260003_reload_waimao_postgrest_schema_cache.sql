-- 新增独立 schema 后刷新 PostgREST schema cache，避免首次部署时仍读取旧缓存。
notify pgrst, 'reload schema';

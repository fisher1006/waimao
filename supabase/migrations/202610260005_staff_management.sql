-- 员工账号管理：启用/停用状态。停用后后端拒绝登录并清理会话。
alter table waimao.profiles
  add column if not exists active boolean not null default true;

create index if not exists waimao_profiles_role_active_idx
  on waimao.profiles (role, active, created_at desc);

notify pgrst, 'reload schema';

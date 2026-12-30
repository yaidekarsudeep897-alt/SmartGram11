insert into public.states (name, code, active)
values ('Karnataka', 'KA', true)
on conflict (name) do update set code = excluded.code, active = true;

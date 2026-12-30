create extension if not exists pgcrypto;

create table if not exists public.states (
  id uuid primary key default gen_random_uuid(),
  name text not null unique,
  code text,
  active boolean not null default true,
  created_at timestamptz not null default now()
);

create table if not exists public.districts (
  id uuid primary key default gen_random_uuid(),
  state_id uuid not null references public.states(id) on delete cascade,
  name text not null,
  active boolean not null default true,
  unique(state_id, name)
);
create index if not exists districts_lookup_idx on public.districts(state_id, active);

create table if not exists public.taluks (
  id uuid primary key default gen_random_uuid(),
  district_id uuid not null references public.districts(id) on delete cascade,
  name text not null,
  active boolean not null default true,
  unique(district_id, name)
);
create index if not exists taluks_lookup_idx on public.taluks(district_id, active);

create table if not exists public.gram_panchayats (
  id uuid primary key default gen_random_uuid(),
  taluk_id uuid not null references public.taluks(id) on delete cascade,
  name text not null,
  lgd_code text not null unique,
  active boolean not null default true,
  unique(taluk_id, name)
);
create index if not exists gram_panchayats_lookup_idx on public.gram_panchayats(taluk_id, active);

create table if not exists public.profiles (
  id uuid primary key references auth.users(id) on delete cascade,
  full_name text not null,
  email text not null,
  mobile_number text,
  role text not null default 'citizen' check (role in ('citizen','officer','admin')),
  state_id uuid references public.states(id),
  district_id uuid references public.districts(id),
  taluk_id uuid references public.taluks(id),
  gram_panchayat_id uuid references public.gram_panchayats(id),
  village_name text,
  residential_address text,
  account_status text not null default 'active' check (account_status in ('active','disabled','pending')),
  created_at timestamptz not null default now(),
  updated_at timestamptz not null default now(),
  unique(email),
  unique(mobile_number)
);

create or replace function public.current_profile_role()
returns text language sql stable security definer set search_path = public as
$$ select role from public.profiles where id = auth.uid() $$;

alter table public.states enable row level security;
alter table public.districts enable row level security;
alter table public.taluks enable row level security;
alter table public.gram_panchayats enable row level security;
alter table public.profiles enable row level security;

create policy public_location_read on public.states for select using (active);
create policy public_location_read on public.districts for select using (active);
create policy public_location_read on public.taluks for select using (active);
create policy public_location_read on public.gram_panchayats for select using (active);

create policy profile_owner_read on public.profiles for select using (id = auth.uid());
create policy profile_owner_update on public.profiles for update
  using (id = auth.uid())
  with check (id = auth.uid() and role = 'citizen');
create policy admin_profile_read on public.profiles for select
  using (public.current_profile_role() = 'admin');

create or replace function public.handle_new_user()
returns trigger language plpgsql security definer set search_path = public as $$
begin
  insert into public.profiles (
    id, full_name, email, mobile_number, role,
    state_id, district_id, taluk_id, gram_panchayat_id,
    village_name, residential_address
  )
  values (
    new.id,
    coalesce(new.raw_user_meta_data->>'full_name',''),
    coalesce(new.email,''),
    nullif(new.raw_user_meta_data->>'mobile_number',''),
    'citizen',
    nullif(new.raw_user_meta_data->>'state_id','')::uuid,
    nullif(new.raw_user_meta_data->>'district_id','')::uuid,
    nullif(new.raw_user_meta_data->>'taluk_id','')::uuid,
    nullif(new.raw_user_meta_data->>'gram_panchayat_id','')::uuid,
    nullif(new.raw_user_meta_data->>'village_name',''),
    nullif(new.raw_user_meta_data->>'residential_address','')
  )
  on conflict (id) do nothing;
  return new;
end;
$$;
drop trigger if exists on_auth_user_created on auth.users;
create trigger on_auth_user_created
  after insert on auth.users
  for each row execute procedure public.handle_new_user();

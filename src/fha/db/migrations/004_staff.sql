create table staff (
    id bigserial primary key,
    username text not null unique,
    display_name text not null default '',
    role text not null check (role in ('ops', 'supervisor', 'admin')),
    password_hash text not null,
    active boolean not null default true,
    failed_signins integer not null default 0,
    locked_until timestamptz,
    created_at timestamptz not null default now()
);

create table sessions (
    token_hash text primary key,
    staff_id bigint not null references staff on delete cascade,
    csrf text not null,
    created_at timestamptz not null default now(),
    expires_at timestamptz not null
);

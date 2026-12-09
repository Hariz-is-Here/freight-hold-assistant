create extension if not exists vector;

create table vault (
    id bigserial primary key,
    kind text not null,
    token text not null,
    lookup bytea not null,
    value_enc bytea not null,
    party_id text,
    origin text not null,
    created_at timestamptz not null default now(),
    unique (kind, lookup)
);

create index vault_token on vault (token);

create table audit_log (
    id bigserial primary key,
    at timestamptz not null default now(),
    actor text not null,
    action text not null,
    object_type text,
    object_id text,
    detail jsonb not null default '{}'::jsonb
);

create index audit_log_object on audit_log (object_type, object_id);

create or replace function audit_log_no_change() returns trigger language plpgsql as $$
begin
    raise exception 'audit_log is append only';
end;
$$;

create trigger audit_log_append_only before update or delete on audit_log
    for each row execute function audit_log_no_change();

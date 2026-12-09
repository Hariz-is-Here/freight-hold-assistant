alter table staff add column email text not null default '';

create table chat_links (
    chat_token text primary key,
    party_id text not null,
    linked_by text not null,
    linked_at timestamptz not null default now(),
    active boolean not null default true
);

create table desk_state (
    key text primary key,
    value text not null
);

create table tickets (
    id bigserial primary key,
    chat_token text not null,
    party_id text,
    job_no text,
    status text not null default 'New' check (status in ('New', 'Pending review', 'Manual reply needed', 'Approved', 'Sent', 'Rejected', 'Closed')),
    assigned_to bigint references staff,
    intent text not null default '',
    language text not null default '',
    draft text not null default '',
    sources jsonb not null default '[]'::jsonb,
    manual_reason text not null default '',
    agent_runs integer not null default 0,
    locked_until timestamptz,
    created_at timestamptz not null default now(),
    updated_at timestamptz not null default now(),
    drafted_at timestamptz,
    reminder_sent_at timestamptz
);

create index tickets_status on tickets (status);

create table ticket_messages (
    id bigserial primary key,
    ticket_id bigint references tickets on delete cascade,
    update_id bigint unique,
    chat_token text not null,
    direction text not null check (direction in ('in', 'out')),
    text text not null,
    sent_at timestamptz not null default now()
);

create table ticket_changes (
    id bigserial primary key,
    ticket_id bigint not null references tickets on delete cascade,
    actor text not null,
    action text not null,
    before text not null default '',
    after text not null default '',
    reason text not null default '',
    at timestamptz not null default now()
);

create table outbox (
    id bigserial primary key,
    ticket_id bigint not null unique references tickets on delete cascade,
    chat_token text not null,
    text text not null,
    status text not null default 'queued' check (status in ('queued', 'sending', 'sent', 'blocked')),
    error text not null default '',
    created_at timestamptz not null default now(),
    sent_at timestamptz
);

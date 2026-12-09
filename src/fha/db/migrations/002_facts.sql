create table jobs (
    job_no text primary key,
    direction text not null,
    customer text not null default '',
    bl_no text not null default '',
    carrier_code text not null default '',
    vessel text not null default '',
    voyage text not null default '',
    terminal text not null default '',
    eta_etd date,
    status text not null default '',
    source text not null
);

create table containers (
    job_no text not null references jobs on delete cascade,
    container_no text not null,
    size text not null default '',
    type text not null default '',
    discharged date,
    gate_out date,
    gate_in date,
    empty_returned date,
    check_digit_ok boolean not null default true,
    source text not null,
    primary key (job_no, container_no)
);
create index containers_no on containers (container_no);

create table charges (
    id bigserial primary key,
    job_no text not null references jobs on delete cascade,
    line_no integer not null,
    code text not null,
    description text not null default '',
    currency text not null default '',
    amount numeric(14, 2) not null,
    rate numeric(14, 6) not null,
    invoice_no text not null default '',
    posted date,
    source text not null
);

create table customs (
    id bigserial primary key,
    job_no text not null references jobs on delete cascade,
    form_type text not null,
    form_no text not null default '',
    submitted date,
    status text not null default '',
    approved date,
    hs_code text not null default '',
    source text not null
);

create table permits (
    id bigserial primary key,
    job_no text not null references jobs on delete cascade,
    permit_type text not null default '',
    permit_no text not null default '',
    applied date,
    approved date,
    status text not null default '',
    source text not null
);

create table documents (
    id bigserial primary key,
    job_no text references jobs on delete cascade,
    file text not null,
    pages text not null default '',
    kind text not null,
    number text not null default '',
    issued date,
    how_linked text not null default '',
    fields jsonb not null default '{}',
    problems jsonb not null default '[]',
    from_scan boolean not null default false
);
create index documents_job on documents (job_no);

create table mismatches (
    id bigserial primary key,
    job_no text not null references jobs on delete cascade,
    field text not null,
    seen jsonb not null,
    note text not null default '',
    cosmetic boolean not null default false
);

create table messages (
    id bigserial primary key,
    kind text not null,
    source text not null unique,
    sent timestamptz,
    sender_kind text not null default '',
    sender_party text not null default '',
    subject text not null default '',
    body text not null default '',
    text_hash text not null
);

create table message_links (
    message_id bigint not null references messages on delete cascade,
    job_no text not null references jobs on delete cascade,
    how text not null,
    primary key (message_id, job_no)
);
create index message_links_job on message_links (job_no);

create table data_notes (
    id bigserial primary key,
    job_no text references jobs on delete cascade,
    kind text not null,
    note text not null,
    source text not null default ''
);
create index data_notes_job on data_notes (job_no);

create table events (
    id bigserial primary key,
    job_no text not null references jobs on delete cascade,
    on_date date,
    kind text not null,
    cause text not null default '',
    stage text not null default '',
    party text not null default '',
    summary text not null default '',
    quote text not null default '',
    source text not null,
    message_id bigint references messages on delete cascade,
    made_by text not null,
    model text not null default '',
    prompt_version text not null default ''
);
create index events_job on events (job_no);

create table model_cache (
    key text primary key,
    task text not null,
    model text not null,
    prompt_version text not null,
    output jsonb not null,
    input_tokens integer not null default 0,
    output_tokens integer not null default 0,
    created_at timestamptz not null default now()
);

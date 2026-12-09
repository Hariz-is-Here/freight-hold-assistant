create table kb_chunks (
    id bigserial primary key,
    source text not null check (source in ('procedure', 'case')),
    doc_code text not null,
    version integer,
    title text not null,
    section text not null,
    heading text not null default '',
    page integer not null,
    file text not null,
    current boolean not null,
    case_info jsonb not null default '{}'::jsonb,
    text text not null,
    tsv tsvector generated always as (to_tsvector('english', title || ' ' || heading || ' ' || text)) stored,
    embedding vector
);

create index kb_chunks_tsv on kb_chunks using gin (tsv);

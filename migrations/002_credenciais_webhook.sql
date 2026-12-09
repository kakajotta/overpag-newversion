begin;

create table public.overpag_webhooks (
    id_cliente text primary key,
    token_sha256 text not null unique check (token_sha256 ~ '^[0-9a-f]{64}$')
);

alter table public.overpag_webhooks enable row level security;
revoke all on public.overpag_webhooks from public, anon, authenticated;
grant select on public.overpag_webhooks to service_role;

commit;

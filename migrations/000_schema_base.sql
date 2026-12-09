begin;

-- Base mínima da API OverPag. Execute em um projeto Supabase novo.
create table public.postos (
    id_posto text primary key check (id_posto ~ '^[A-Za-z0-9_-]{1,64}$'),
    id_cliente text not null,
    tipo_servico text not null check (tipo_servico ~ '^[a-z][a-z0-9_-]{0,31}$'),
    preco_pix numeric(12, 2) not null check (preco_pix > 0),
    tempo_segundos integer not null check (tempo_segundos between 1 and 3600),
    access_token text,
    token_pontuax text,
    created_at timestamptz not null default now()
);

create index postos_id_cliente on public.postos (id_cliente);
create index postos_token_pontuax on public.postos (token_pontuax) where token_pontuax is not null;

create table public.pagamentos (
    id bigint generated always as identity primary key,
    id_pix bigint unique check (id_pix > 0),
    id_maquina text not null references public.postos (id_posto),
    valor numeric(12, 2) not null check (valor > 0),
    tipo_pagamento text not null default 'pix' check (tipo_pagamento in ('pix', 'moeda')),
    status text not null,
    processado boolean not null default false,
    created_at timestamptz not null default now(),
    check ((tipo_pagamento = 'pix') = (id_pix is not null))
);

create index pagamentos_maquina_data on public.pagamentos (id_maquina, created_at desc);

create table public.vouchers (
    id bigint generated always as identity primary key,
    codigo_barras text not null,
    id_cliente text not null,
    tipo_servico text not null check (tipo_servico ~ '^[a-z][a-z0-9_-]{0,31}$'),
    status text not null default 'pendente',
    created_at timestamptz not null default now()
);

alter table public.postos enable row level security;
alter table public.pagamentos enable row level security;
alter table public.vouchers enable row level security;

revoke all on public.postos, public.pagamentos, public.vouchers from public, anon, authenticated;
revoke all on sequence public.pagamentos_id_seq, public.vouchers_id_seq from public, anon, authenticated;
grant select on public.postos, public.pagamentos, public.vouchers to service_role;
grant insert on public.pagamentos, public.vouchers to service_role;
grant update (processado) on public.pagamentos to service_role;
grant update (status) on public.vouchers to service_role;
grant usage on sequence public.pagamentos_id_seq, public.vouchers_id_seq to service_role;

commit;

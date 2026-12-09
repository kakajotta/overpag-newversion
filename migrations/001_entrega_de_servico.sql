begin;

-- As tabelas postos, pagamentos e vouchers são as do banco-base do OverPag.
create table public.overpag_maquinas (
    id_maquina text primary key,
    token_sha256 text not null unique check (token_sha256 ~ '^[0-9a-f]{64}$'),
    habilitada boolean not null default true,
    rearmar_pix boolean not null default false
);

create table public.overpag_comandos (
    id uuid primary key default gen_random_uuid(),
    ordem bigint generated always as identity unique,
    id_maquina text not null references public.overpag_maquinas,
    origem text not null check (origem in ('pix', 'voucher')),
    id_pix bigint,
    id_tentativa_voucher uuid,
    codigo_voucher text,
    tempo_liberado integer not null check (tempo_liberado between 1 and 3600),
    tentativa_execucao uuid,
    estado text not null default 'pendente'
        check (estado in ('pendente', 'reservado', 'concluido', 'incerto')),
    criado_em timestamptz not null default now(),
    atualizado_em timestamptz not null default now(),
    unique (id_maquina, id_tentativa_voucher),
    check ((estado = 'pendente') = (tentativa_execucao is null)),
    check (
        (origem = 'pix' and id_pix is not null and id_tentativa_voucher is null and codigo_voucher is null)
        or (origem = 'voucher' and id_pix is null and id_tentativa_voucher is not null and codigo_voucher is not null)
    )
);

create index overpag_comandos_pendentes
    on public.overpag_comandos (id_maquina, ordem) where estado = 'pendente';
create unique index overpag_comandos_um_reservado
    on public.overpag_comandos (id_maquina) where estado = 'reservado';

create table public.overpag_pix (
    id_cliente text not null,
    id_pix bigint not null,
    id_maquina text not null references public.overpag_maquinas,
    valor numeric(12, 2) not null check (valor > 0),
    primary key (id_cliente, id_pix)
);

create table public.overpag_rearmes (
    id uuid primary key default gen_random_uuid(),
    id_cliente text not null,
    id_pix bigint not null,
    id_maquina text not null references public.overpag_maquinas,
    valor numeric(12, 2) not null check (valor > 0),
    disponivel_em timestamptz not null default (now() + interval '2 seconds'),
    lease uuid,
    tentativas integer not null default 0,
    concluido_em timestamptz,
    erro text,
    unique (id_cliente, id_pix),
    foreign key (id_cliente, id_pix) references public.overpag_pix
);

create index overpag_rearmes_pendentes
    on public.overpag_rearmes (disponivel_em) where concluido_em is null;

create table public.overpag_moedas (
    id_maquina text not null references public.overpag_maquinas,
    evento uuid not null,
    valor numeric(12, 2) not null check (valor > 0),
    primary key (id_maquina, evento)
);

create table public.overpag_emissoes (
    id_cliente text not null,
    pedido uuid not null,
    tipo_servico text not null,
    codigo text not null unique,
    primary key (id_cliente, pedido)
);

-- Aborta se os dados existentes tiverem códigos duplicados dentro do cliente.
create unique index overpag_vouchers_cliente_codigo
    on public.vouchers (id_cliente, codigo_barras);

create function public.overpag_receber_pix(p_cliente text, p_referencia text, p_pix bigint, p_valor numeric)
returns text language plpgsql set search_path = '' as $$
declare
    posto record;
    liberavel boolean;
begin
    -- Suporta o external_id exato e referências de pedido external_id_sufixo.
    -- O prefixo mais longo distingue, por exemplo, caixa e caixa_lavadora.
    select p.id_posto, p.id_cliente, p.preco_pix, p.tempo_segundos, m.rearmar_pix
    into posto
    from public.postos p
    join public.overpag_maquinas m on m.id_maquina = p.id_posto and m.habilitada
    where p.id_cliente = p_cliente
      and (p_referencia = p.id_posto or starts_with(p_referencia, p.id_posto || '_'))
    order by length(p.id_posto) desc
    limit 1;

    if not found then
        return 'ignorado';
    end if;

    insert into public.overpag_pix (id_cliente, id_pix, id_maquina, valor)
    values (posto.id_cliente, p_pix, posto.id_posto, p_valor)
    on conflict do nothing;
    if not found then
        return 'duplicado';
    end if;

    liberavel := coalesce(
        posto.preco_pix > 0 and p_valor >= posto.preco_pix and posto.tempo_segundos between 1 and 3600,
        false
    );

    insert into public.pagamentos (id_pix, valor, status, processado, id_maquina)
    values (p_pix, p_valor, 'approved', not liberavel, posto.id_posto);

    if liberavel then
        insert into public.overpag_comandos (id_maquina, origem, id_pix, tempo_liberado)
        values (posto.id_posto, 'pix', p_pix, posto.tempo_segundos);
    end if;

    if posto.rearmar_pix and posto.preco_pix > 0 then
        insert into public.overpag_rearmes (id_cliente, id_pix, id_maquina, valor)
        values (posto.id_cliente, p_pix, posto.id_posto, posto.preco_pix)
        on conflict do nothing;
    end if;

    return case when liberavel then 'registrado' else 'sem_liberacao' end;
end;
$$;

create function public.overpag_poll(p_maquina text, p_token_sha256 text)
returns jsonb language sql stable set search_path = '' as $$
    select jsonb_strip_nulls(jsonb_build_object(
        'status', case when c.id is null then 'pendente' else 'aprovado' end,
        'preco_pix', p.preco_pix,
        'tempo_segundos', p.tempo_segundos,
        'command_id', c.id,
        'id_pix', c.id_pix::text,
        'origem', c.origem,
        'tempo_liberado', c.tempo_liberado
    ))
    from public.overpag_maquinas m
    join public.postos p on p.id_posto = m.id_maquina
    left join public.overpag_comandos c on c.id = coalesce(
        (select reservado.id from public.overpag_comandos reservado
         where reservado.id_maquina = m.id_maquina and reservado.estado = 'reservado'),
        (select pendente.id from public.overpag_comandos pendente
         where pendente.id_maquina = m.id_maquina and pendente.estado = 'pendente'
         order by pendente.ordem limit 1)
    )
    where m.id_maquina = p_maquina and m.token_sha256 = p_token_sha256 and m.habilitada;
$$;

create function public.overpag_resgatar_voucher(p_maquina text, p_codigo text, p_tentativa uuid)
returns jsonb language plpgsql set search_path = '' as $$
declare
    comando public.overpag_comandos;
    posto record;
begin
    perform 1 from public.overpag_maquinas where id_maquina = p_maquina for update;

    select * into comando from public.overpag_comandos
    where id_maquina = p_maquina and id_tentativa_voucher = p_tentativa;
    if found then
        if comando.codigo_voucher <> p_codigo then
            return jsonb_build_object('status', 'conflito');
        end if;
        return jsonb_build_object('status', 'enfileirado', 'command_id', comando.id);
    end if;

    select id_cliente, tipo_servico, tempo_segundos into posto
    from public.postos where id_posto = p_maquina;
    if not found or posto.tempo_segundos is null or posto.tempo_segundos not between 1 and 3600 then
        return jsonb_build_object('status', 'indisponivel');
    end if;

    update public.vouchers set status = 'usado'
    where codigo_barras = p_codigo and id_cliente = posto.id_cliente
      and tipo_servico = posto.tipo_servico and status = 'pendente';
    if not found then
        return jsonb_build_object('status', 'negado');
    end if;

    insert into public.overpag_comandos
        (id_maquina, origem, id_tentativa_voucher, codigo_voucher, tempo_liberado)
    values (p_maquina, 'voucher', p_tentativa, p_codigo, posto.tempo_segundos)
    returning * into comando;
    return jsonb_build_object('status', 'enfileirado', 'command_id', comando.id);
end;
$$;

create function public.overpag_cliente_pontuax(p_token text)
returns text language sql stable set search_path = '' as $$
    select case when count(distinct id_cliente) = 1 then min(id_cliente) end
    from public.postos where token_pontuax = p_token;
$$;

create function public.overpag_emitir_voucher(p_cliente text, p_pedido uuid, p_servico text, p_codigo text)
returns jsonb language plpgsql set search_path = '' as $$
declare
    emissao public.overpag_emissoes;
begin
    insert into public.overpag_emissoes (id_cliente, pedido, tipo_servico, codigo)
    values (p_cliente, p_pedido, p_servico, p_codigo) on conflict do nothing
    returning * into emissao;
    if found then
        insert into public.vouchers (codigo_barras, id_cliente, tipo_servico, status)
        values (p_codigo, p_cliente, p_servico, 'pendente');
    else
        select * into emissao from public.overpag_emissoes
        where id_cliente = p_cliente and pedido = p_pedido;
        if not found then
            raise unique_violation using message = 'Código de voucher já registrado';
        end if;
    end if;
    if emissao.tipo_servico <> p_servico then
        return jsonb_build_object('status', 'conflito');
    end if;
    return jsonb_build_object('status', 'sucesso', 'codigo_barras', emissao.codigo);
end;
$$;

create function public.overpag_reservar(p_maquina text, p_comando uuid, p_execucao uuid)
returns boolean language plpgsql set search_path = '' as $$
declare
    comando public.overpag_comandos;
begin
    perform 1 from public.overpag_maquinas where id_maquina = p_maquina for update;

    select * into comando from public.overpag_comandos
    where id_maquina = p_maquina and estado = 'reservado';
    if found then
        return comando.id = p_comando and comando.tentativa_execucao = p_execucao;
    end if;

    update public.overpag_comandos set estado = 'reservado', tentativa_execucao = p_execucao, atualizado_em = now()
    where id = p_comando and id = (
        select id from public.overpag_comandos
        where id_maquina = p_maquina and estado = 'pendente' order by ordem limit 1
    );
    return found;
end;
$$;

create function public.overpag_finalizar(p_maquina text, p_comando uuid, p_execucao uuid, p_estado text)
returns boolean language plpgsql set search_path = '' as $$
declare
    comando public.overpag_comandos;
begin
    if p_estado is null or p_estado not in ('concluido', 'incerto') then
        return false;
    end if;

    perform 1 from public.overpag_maquinas where id_maquina = p_maquina for update;

    update public.overpag_comandos set estado = p_estado, atualizado_em = now()
    where id = p_comando and id_maquina = p_maquina
      and tentativa_execucao = p_execucao and estado = 'reservado'
    returning * into comando;

    if found then
        if comando.id_pix is not null and p_estado = 'concluido' then
            update public.pagamentos set processado = true
            where id_pix = comando.id_pix and id_maquina = p_maquina;
        end if;
        return true;
    end if;

    return exists (
        select 1 from public.overpag_comandos where id = p_comando and id_maquina = p_maquina
          and tentativa_execucao = p_execucao and estado = p_estado
    );
end;
$$;

create function public.overpag_registrar_moeda(p_maquina text, p_evento uuid, p_valor numeric)
returns boolean language plpgsql set search_path = '' as $$
begin
    insert into public.overpag_moedas (id_maquina, evento, valor)
    values (p_maquina, p_evento, p_valor) on conflict do nothing;
    if found then
        insert into public.pagamentos (id_maquina, valor, tipo_pagamento, status, processado)
        values (p_maquina, p_valor, 'moeda', 'approved', true);
        return true;
    end if;
    return exists (
        select 1 from public.overpag_moedas where id_maquina = p_maquina
          and evento = p_evento and valor = p_valor
    );
end;
$$;

create function public.overpag_pegar_rearme(p_lease uuid)
returns setof public.overpag_rearmes language plpgsql set search_path = '' as $$
begin
    -- Serializa a aquisição, inclusive se dois workers encontrarem tarefas para o mesmo caixa.
    perform pg_advisory_xact_lock(716382514);
    return query
    update public.overpag_rearmes
    set lease = p_lease, tentativas = tentativas + 1, disponivel_em = now() + interval '90 seconds'
    where id = (
        select r.id from public.overpag_rearmes r
        where r.concluido_em is null and r.disponivel_em <= now()
          and not exists (
              select 1 from public.overpag_rearmes outra
              where outra.id_maquina = r.id_maquina and outra.concluido_em is null
                and outra.id <> r.id
                and (outra.id_pix < r.id_pix or (outra.lease is not null and outra.disponivel_em > now()))
          )
        order by r.disponivel_em, r.id
        limit 1
    )
    returning *;
end;
$$;

create function public.overpag_finalizar_rearme(p_id uuid, p_lease uuid, p_erro text)
returns void language sql set search_path = '' as $$
    update public.overpag_rearmes
    set lease = null,
        concluido_em = case when p_erro is null then now() end,
        erro = p_erro,
        disponivel_em = now() + make_interval(secs => least(900, 5 * (1 << least(tentativas, 8))))
    where id = p_id and lease = p_lease;
$$;

do $$
declare
    objeto record;
begin
    for objeto in
        select tablename from pg_tables where schemaname = 'public' and starts_with(tablename, 'overpag_')
    loop
        execute format('alter table public.%I enable row level security', objeto.tablename);
        execute format('revoke all on table public.%I from public, anon, authenticated', objeto.tablename);
        execute format('grant select, insert, update, delete on table public.%I to service_role', objeto.tablename);
    end loop;
    for objeto in
        select p.oid::regprocedure as assinatura
        from pg_proc p join pg_namespace n on n.oid = p.pronamespace
        where n.nspname = 'public' and starts_with(p.proname, 'overpag_')
    loop
        execute format('revoke all on function %s from public, anon, authenticated', objeto.assinatura);
        execute format('grant execute on function %s to service_role', objeto.assinatura);
    end loop;
end;
$$;

commit;

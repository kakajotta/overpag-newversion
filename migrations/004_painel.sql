begin;

alter table public.overpag_maquinas
    add column ultimo_contato timestamptz,
    add column rotulos text[] not null default '{}',
    add column boot uuid,
    add column ultima_presenca timestamptz,
    add column firmware text;

-- A entrega manual tem a mesma reserva e confirmação das entregas pagas.
alter table public.overpag_comandos
    drop constraint overpag_comandos_origem_check,
    drop constraint overpag_comandos_estado_check,
    drop constraint overpag_comandos_check,
    drop constraint overpag_comandos_check1,
    add check (origem in ('pix','voucher','manual')),
    add check (estado in ('pendente','reservado','concluido','incerto','expirado')),
    add check ((estado in ('pendente','expirado')) = (tentativa_execucao is null)),
    add check ((origem = 'pix' and id_pix is not null and id_tentativa_voucher is null and codigo_voucher is null)
        or (origem = 'voucher' and id_pix is null and id_tentativa_voucher is not null and codigo_voucher is not null)
        or (origem = 'manual' and id_pix is null and id_tentativa_voucher is null and codigo_voucher is null));

alter table public.overpag_rearmes alter column id_pix drop not null,
    add column criado_em timestamptz not null default now();

create index overpag_rearmes_manuais on public.overpag_rearmes(id_maquina, criado_em desc) where id_pix is null;
create index overpag_comandos_manuais on public.overpag_comandos(id_maquina, criado_em desc) where origem='manual';

create table public.overpag_manutencao (
    id uuid primary key,
    id_maquina text not null references public.overpag_maquinas,
    tipo text not null check (tipo in ('reiniciar','atualizar')),
    estado text not null default 'pendente' check (estado in ('pendente','executando','concluido','falhou','expirado','incerto')),
    criado_em timestamptz not null default now(),
    boot_origem uuid,
    sha256 text,
    firmware_destino text,
    imagem bytea,
    detalhe text
);
create index overpag_manutencao_historico on public.overpag_manutencao(id_maquina, criado_em desc);
create unique index overpag_manutencao_aberta on public.overpag_manutencao(id_maquina)
    where estado in ('pendente','executando');
alter table public.overpag_manutencao enable row level security;
revoke all on public.overpag_manutencao from public, anon, authenticated;
grant select, insert, update on public.overpag_manutencao to service_role;

create function public.overpag_expirar(p_maquina text) returns void language plpgsql set search_path = '' as $$
begin
    update public.overpag_comandos set estado='expirado', atualizado_em=now()
    where id_maquina=p_maquina and origem='manual' and estado='pendente' and criado_em < now()-interval '90 seconds';
    update public.overpag_manutencao set estado=case estado when 'pendente' then 'expirado' else 'incerto' end, imagem=null
    where id_maquina=p_maquina and ((estado='pendente' and criado_em < now()-interval '90 seconds')
        or (estado='executando' and criado_em < now()-interval '10 minutes'));
end;
$$;

alter function public.overpag_poll(text,text) rename to overpag_poll_dados;
create function public.overpag_poll(p_maquina text,p_token_sha256 text) returns jsonb language plpgsql set search_path = '' as $$
begin
    if not exists(select from public.overpag_maquinas where id_maquina=p_maquina and token_sha256=p_token_sha256 and habilitada)
        then return null; end if;
    update public.overpag_maquinas set ultimo_contato=now() where id_maquina=p_maquina
        and (ultimo_contato is null or ultimo_contato < now()-interval '25 seconds');
    perform public.overpag_expirar(p_maquina);
    return public.overpag_poll_dados(p_maquina,p_token_sha256);
end;
$$;

alter function public.overpag_reservar(text,uuid,uuid) rename to overpag_reservar_entrega;
create function public.overpag_reservar(p_maquina text,p_comando uuid,p_execucao uuid) returns boolean language plpgsql set search_path = '' as $$
begin
    perform 1 from public.overpag_maquinas where id_maquina=p_maquina for update;
    perform public.overpag_expirar(p_maquina);
    return public.overpag_reservar_entrega(p_maquina,p_comando,p_execucao);
end;
$$;

create function public.overpag_painel_rotulos(p_maquina text,p_rotulos text[]) returns boolean language plpgsql set search_path = '' as $$
begin
    update public.overpag_maquinas set rotulos=p_rotulos where id_maquina=p_maquina;
    return found;
end;
$$;

create function public.overpag_painel_acao(p_maquina text,p_id uuid,p_tipo text,
    p_sha text default null,p_destino text default null,p_imagem text default null)
returns text language plpgsql set search_path = '' as $$
declare
    m public.overpag_maquinas;
    p public.postos;
begin
    select * into m from public.overpag_maquinas where id_maquina=p_maquina for update;
    if not found then return 'ausente'; end if;
    select * into p from public.postos where id_posto=p_maquina;
    if not found then return 'ausente'; end if;
    perform public.overpag_expirar(p_maquina);
    if exists(select from public.overpag_comandos where id=p_id and id_maquina=p_maquina and origem='manual' and p_tipo='liberar')
        or exists(select from public.overpag_rearmes where id=p_id and id_maquina=p_maquina and id_pix is null and p_tipo='renovar')
        or exists(select from public.overpag_manutencao where id=p_id and id_maquina=p_maquina and tipo=p_tipo and sha256 is not distinct from p_sha)
        then return 'ok'; end if;
    if not m.habilitada then return 'desabilitada'; end if;
    if p_tipo='renovar' then
        if exists(select from public.overpag_rearmes where id_maquina=p_maquina and id_pix is null and concluido_em is null)
            then return 'ocupada'; end if;
        insert into public.overpag_rearmes(id,id_maquina,id_cliente,valor,disponivel_em)
            values(p_id,p_maquina,p.id_cliente,p.preco_pix,now());
        return 'ok';
    end if;
    if m.ultimo_contato is null or m.ultimo_contato < now()-interval '90 seconds' then return 'offline'; end if;
    if exists(select from public.overpag_manutencao where id_maquina=p_maquina and estado in ('pendente','executando'))
        or exists(select from public.overpag_comandos where id_maquina=p_maquina and estado in ('pendente','reservado'))
        then return 'ocupada'; end if;
    if p_tipo='liberar' then
        insert into public.overpag_comandos(id,id_maquina,origem,tempo_liberado) values(p_id,p_maquina,'manual',p.tempo_segundos);
    elsif p_tipo in ('atualizar','reiniciar') then
        if m.ultima_presenca is null or m.ultima_presenca < now()-interval '90 seconds' then return 'legado'; end if;
        if p_tipo='atualizar' and p_destino=m.firmware then return 'mesma_versao'; end if;
        insert into public.overpag_manutencao(id,id_maquina,tipo,sha256,firmware_destino,imagem)
            values(p_id,p_maquina,p_tipo,p_sha,p_destino,decode(p_imagem,'base64'));
    else return 'invalida';
    end if;
    return 'ok';
end;
$$;

create function public.overpag_presenca(p_maquina text,p_token_sha256 text,p_boot uuid,p_firmware text)
returns jsonb language plpgsql set search_path = '' as $$
declare acao jsonb;
begin
    update public.overpag_maquinas set ultimo_contato=now(),ultima_presenca=now(),boot=p_boot,firmware=p_firmware
        where id_maquina=p_maquina and token_sha256=p_token_sha256 and habilitada;
    if not found then return null; end if;
    update public.overpag_manutencao set estado=case when tipo='reiniciar' or firmware_destino=p_firmware
        then 'concluido' else 'falhou' end, imagem=null
        where id_maquina=p_maquina and estado='executando' and boot_origem<>p_boot;
    perform public.overpag_expirar(p_maquina);
    select jsonb_build_object('id',id,'tipo',tipo,'sha256',sha256) into acao from public.overpag_manutencao
        where id_maquina=p_maquina and estado in ('pendente','executando');
    return coalesce(acao,'{}'::jsonb);
end;
$$;

create function public.overpag_assumir_manutencao(p_maquina text,p_id uuid,p_boot uuid) returns boolean language plpgsql set search_path = '' as $$
begin
    perform 1 from public.overpag_maquinas where id_maquina=p_maquina and boot=p_boot and habilitada for update;
    if not found then return false; end if;
    perform public.overpag_expirar(p_maquina);
    if exists(select from public.overpag_comandos where id_maquina=p_maquina and estado in ('pendente','reservado')) then return false; end if;
    update public.overpag_manutencao set estado='executando',boot_origem=p_boot where id=p_id and id_maquina=p_maquina
        and (estado='pendente' or (estado='executando' and boot_origem=p_boot));
    return found;
end;
$$;

create function public.overpag_falha_manutencao(p_maquina text,p_id uuid,p_boot uuid,p_detalhe text) returns boolean language plpgsql set search_path = '' as $$
begin
    update public.overpag_manutencao set estado='falhou',detalhe=p_detalhe,imagem=null
        where id=p_id and id_maquina=p_maquina and boot_origem=p_boot and estado in ('executando','falhou');
    return found;
end;
$$;

create function public.overpag_painel_lista() returns jsonb language sql stable set search_path = '' as $$
    select coalesce(jsonb_agg(to_jsonb(f) order by f.id_maquina),'[]'::jsonb) from (
        select m.id_maquina,p.id_cliente,p.tempo_segundos,m.habilitada,m.ultimo_contato,m.rotulos,case when m.ultima_presenca >= now()-interval '90 seconds' then m.firmware end as firmware,
            coalesce(m.ultimo_contato >= now()-interval '90 seconds',false) as online,
            (select coalesce(jsonb_agg(to_jsonb(h) order by h.criado_em desc),'[]'::jsonb) from (
                select * from (
                    select id,'liberar' as tipo,case when estado='pendente' and criado_em < now()-interval '90 seconds' then 'expirado' else estado end as estado,
                        criado_em,null::text as detalhe from public.overpag_comandos where id_maquina=m.id_maquina and origem='manual'
                    union all
                    select id,'renovar',case when concluido_em is not null then 'concluido' when erro is not null then 'reagendado'
                        when lease is not null then 'executando' else 'pendente' end,criado_em,erro from public.overpag_rearmes
                        where id_maquina=m.id_maquina and id_pix is null
                    union all
                    select id,tipo,case when estado='pendente' and criado_em < now()-interval '90 seconds' then 'expirado'
                        when estado='executando' and criado_em < now()-interval '10 minutes' then 'incerto' else estado end,
                        criado_em,detalhe from public.overpag_manutencao where id_maquina=m.id_maquina
                ) a order by criado_em desc limit 6
            ) h) as historico
        from public.overpag_maquinas m left join public.postos p on p.id_posto=m.id_maquina
    ) f;
$$;

-- Inclui renovações manuais (sem id_pix) na mesma exclusão por caixa do worker.
create or replace function public.overpag_pegar_rearme(p_lease uuid)
returns setof public.overpag_rearmes language plpgsql set search_path = '' as $$
begin
    perform pg_advisory_xact_lock(716382514);
    return query update public.overpag_rearmes set lease=p_lease,tentativas=tentativas+1,disponivel_em=now()+interval '90 seconds'
    where id=(
        select r.id from public.overpag_rearmes r where r.concluido_em is null and r.disponivel_em<=now()
        and not exists(select from public.overpag_rearmes outra where outra.id_maquina=r.id_maquina and outra.id<>r.id
            and outra.concluido_em is null and ((outra.criado_em,coalesce(outra.id_pix,0),outra.id)<(r.criado_em,coalesce(r.id_pix,0),r.id)
                or (outra.lease is not null and outra.disponivel_em>now())))
        order by r.disponivel_em,r.id limit 1
    ) returning *;
end;
$$;

do $$
declare f regprocedure;
begin
    for f in select p.oid::regprocedure from pg_proc p join pg_namespace n on p.pronamespace=n.oid
        where n.nspname='public' and starts_with(p.proname,'overpag_')
    loop
        execute format('revoke all on function %s from public, anon, authenticated',f);
        execute format('grant execute on function %s to service_role',f);
    end loop;
end;
$$;
commit;

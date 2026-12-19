begin;

create index pagamentos_aprovados_data
    on public.pagamentos (created_at) where status = 'approved';

create function public.overpag_painel_faturamento(p_inicio date, p_fim date)
returns jsonb language sql stable set search_path = '' as $$
    with recebimentos as (
        select id_maquina,
            sum(valor * 100) filter (where tipo_pagamento = 'pix') as pix_centavos,
            sum(valor * 100) filter (where tipo_pagamento = 'moeda') as moeda_centavos,
            count(*) as registros
        from public.pagamentos
        where status = 'approved'
          and created_at >= (p_inicio::timestamp at time zone 'America/Sao_Paulo')
          and created_at < ((p_fim + 1)::timestamp at time zone 'America/Sao_Paulo')
        group by id_maquina
    )
    select coalesce(jsonb_agg(jsonb_build_object(
        'id_posto', p.id_cliente,
        'id_maquina', p.id_posto,
        'pix_centavos', coalesce(r.pix_centavos, 0),
        'moeda_centavos', coalesce(r.moeda_centavos, 0),
        'registros', coalesce(r.registros, 0)
    ) order by p.id_cliente, p.id_posto), '[]'::jsonb)
    from public.postos p
    left join recebimentos r on r.id_maquina = p.id_posto;
$$;

revoke all on function public.overpag_painel_faturamento(date, date) from public, anon, authenticated;
grant execute on function public.overpag_painel_faturamento(date, date) to service_role;

commit;

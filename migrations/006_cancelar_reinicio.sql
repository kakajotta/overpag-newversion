begin;

alter table public.overpag_manutencao
    drop constraint overpag_manutencao_estado_check,
    add constraint overpag_manutencao_estado_check
        check (estado in ('pendente','executando','concluido','expirado','falhou','incerto','cancelado'));

create function public.overpag_cancelar_reinicio(p_maquina text,p_id uuid)
returns boolean language plpgsql set search_path = '' as $$
begin
    update public.overpag_manutencao
        set estado='cancelado', imagem=null
        where id=p_id and id_maquina=p_maquina and tipo='reiniciar' and estado in ('pendente','cancelado');
    return found;
end;
$$;

revoke all on function public.overpag_cancelar_reinicio(text,uuid) from public, anon, authenticated;
grant execute on function public.overpag_cancelar_reinicio(text,uuid) to service_role;

commit;

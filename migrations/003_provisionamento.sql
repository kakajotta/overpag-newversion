begin;
-- Uso exclusivo do backend/operador com chave secreta, preservando RLS.
grant insert on public.postos, public.overpag_webhooks to service_role;
commit;

-- Somente em cluster de teste descartável e vazio.
insert into public.postos (id_posto, id_cliente, preco_pix, tempo_segundos, tipo_servico)
values ('caixa_a', 'posto', 2, 240, 'calibrador'),
       ('caixa_a_lavadora', 'posto', 2, 120, 'calibrador'),
       ('caixa_c', 'posto', 3, 240, 'calibrador'),
       ('caixa_d', 'posto', 2, 240, 'calibrador'),
       ('caixa_outro', 'outro', 2, 240, 'calibrador');

insert into public.vouchers (codigo_barras, id_cliente, tipo_servico, status)
values ('VOUCHER1', 'posto', 'calibrador', 'pendente');

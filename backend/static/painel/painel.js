"use strict";
const $ = id => document.getElementById(id);
const INTERVALO_CONSULTA = 10 * 60 * 1000;
const INTERVALO_MANUTENCAO = 5000;
const temaSistema = matchMedia("(prefers-color-scheme: dark)");
let temaSalvo;
try { temaSalvo = localStorage.getItem("overpag-tema"); } catch {}
function aplicarTema() {
  const escuro = temaSalvo ? temaSalvo === "escuro" : temaSistema.matches;
  document.documentElement.dataset.tema = escuro ? "escuro" : "claro";
  $("tema").setAttribute("aria-pressed", String(escuro));
}
$("tema").onclick = () => {
  temaSalvo = document.documentElement.dataset.tema === "escuro" ? "claro" : "escuro";
  try { localStorage.setItem("overpag-tema", temaSalvo); } catch {}
  aplicarTema();
};
temaSistema.addEventListener("change", aplicarTema);
aplicarTema();
const nomes = {liberar:"Liberar serviço", renovar:"Renovar QR Pix", reiniciar:"Reiniciar ESP32", atualizar:"Atualizar firmware", rotulos:"Editar rótulos", cancelar:"Cancelar reinício"};
const icones = {liberar:"▶", renovar:"↻", reiniciar:"⏻", atualizar:"↑", rotulos:"✎"};
const estados = {pendente:"Na fila", reservado:"Reservado pela máquina", concluido:"Concluído", executando:"Em andamento", incerto:"Sem confirmação", expirado:"Expirado", falhou:"Falhou", reagendado:"Nova tentativa agendada", cancelado:"Cancelado"};
let chave = "", frota = [], selecionada, filtro = "todas", atual = false, consulta, edicao;
let consultaFat, registrosFat = [], periodoFat;
const moedaBRL = new Intl.NumberFormat("pt-BR", {style:"currency", currency:"BRL"});
const quantidade = new Intl.NumberFormat("pt-BR");
const formatar = iso => new Date(iso).toLocaleString("pt-BR");
const el = (tag, texto, classe) => {
  const n = document.createElement(tag);
  if (texto !== undefined) n.textContent = texto;
  if (classe) n.className = classe;
  return n;
};
function botao(texto, fn, classe) {
  const b = el("button", texto, classe);
  b.type = "button";
  b.onclick = fn;
  return b;
}
function comIcone(botao, tipo) {
  const icone = el("span", icones[tipo], "action-icon");
  icone.setAttribute("aria-hidden", "true");
  botao.prepend(icone);
  return botao;
}
function sair() {
  consulta?.abort(); consulta = null;
  consultaFat?.abort(); consultaFat = null; periodoFat = null; registrosFat = [];
  $("dadosFat").hidden = true; $("situacaoFat").textContent = "";
  $("tabelaPostoFat").replaceChildren(); $("tabelaMaquinaFat").replaceChildren();
  $("totalFat").textContent = ""; $("pixFat").textContent = ""; $("moedaFat").textContent = "";
  opcoesFat("postoFat", "Todos os postos", []);
  opcoesFat("maquinaFat", "Todas as máquinas", []);
  abrirVista(false);
  chave = ""; frota = []; selecionada = null; atual = false;
  $("modal").close(); $("login").hidden = false; $("painel").hidden = true;
  $("sair").hidden = true; $("chave").value = ""; $("lista").replaceChildren(); $("detalhe").replaceChildren();
}
async function api(caminho, op = {}) {
  const credencial = chave;
  const r = await fetch("/api/painel/" + caminho, {...op, cache:"no-store", headers:{...op.headers, Authorization:"Bearer " + credencial}});
  if (!r.ok) {
    const dados = await r.json().catch(() => ({}));
    const msg = typeof dados.detail === "string" ? dados.detail : "Dados inválidos ou serviço indisponível.";
    if (r.status === 401 && chave === credencial && !op.signal?.aborted) { sair(); $("erroLogin").textContent = msg; }
    throw Error(msg);
  }
  return r.status === 204 ? null : r.json();
}
function abrirVista(financeiro) {
  $("vistaMaquinas").hidden = financeiro;
  $("vistaFaturamento").hidden = !financeiro;
  $("menuMaquinas").setAttribute("aria-pressed", String(!financeiro));
  $("menuFaturamento").setAttribute("aria-pressed", String(financeiro));
}
function iniciarDatasFat() {
  const partes = new Intl.DateTimeFormat("pt-BR", {timeZone:"America/Sao_Paulo", year:"numeric", month:"2-digit", day:"2-digit"})
    .formatToParts(new Date());
  const {year, month, day} = Object.fromEntries(partes.map(p => [p.type, p.value]));
  $("inicioFat").value = `${year}-${month}-01`;
  $("fimFat").value = `${year}-${month}-${day}`;
}
function opcoesFat(id, todos, valores) {
  const select = $(id), anterior = select.value;
  const opcoes = [...new Set(valores)].sort((a, b) => a.localeCompare(b, "pt-BR", {numeric:true}));
  select.replaceChildren(new Option(todos, ""), ...opcoes.map(valor => new Option(valor, valor)));
  if (opcoes.includes(anterior)) select.value = anterior;
}
function maquinasDoPosto() {
  const posto = $("postoFat").value;
  return registrosFat.filter(item => !posto || item.id_posto === posto);
}
function opcoesMaquinasFat() {
  opcoesFat("maquinaFat", "Todas as máquinas", maquinasDoPosto().map(item => item.id_maquina));
}
function resumoVazio() {
  return {pix_centavos:0, moeda_centavos:0, registros:0};
}
function somarRecebimentos(resumo, item) {
  resumo.pix_centavos += item.pix_centavos;
  resumo.moeda_centavos += item.moeda_centavos;
  resumo.registros += item.registros;
  return resumo;
}
const valorBRL = centavos => moedaBRL.format(centavos / 100);
function tabelaFat(destino, legenda, titulos, linhas) {
  const area = $(destino);
  if (!linhas.length) { area.replaceChildren(el("p", "Nenhuma máquina cadastrada no filtro.")); return; }
  const tabela = el("table"), cabecalho = tabela.createTHead().insertRow(), corpo = tabela.createTBody();
  tabela.setAttribute("aria-label", legenda);
  for (const titulo of [...titulos, "Pix", "Moedas", "Total", "Registros"]) {
    const th = el("th", titulo);
    th.scope = "col";
    cabecalho.append(th);
  }
  for (const {nomes, valores} of linhas) {
    const linha = corpo.insertRow();
    const rotulo = el("th", nomes[0]);
    rotulo.scope = "row";
    linha.append(rotulo);
    for (const nome of nomes.slice(1)) linha.insertCell().textContent = nome;
    for (const valor of [valorBRL(valores.pix_centavos), valorBRL(valores.moeda_centavos),
      valorBRL(valores.pix_centavos + valores.moeda_centavos), quantidade.format(valores.registros)]) {
      const celula = linha.insertCell();
      celula.className = "valor-financeiro";
      celula.textContent = valor;
    }
  }
  area.replaceChildren(tabela);
}
function desenharFat() {
  if (!periodoFat) return;
  const maquina = $("maquinaFat").value;
  const filtradas = maquinasDoPosto().filter(item => !maquina || item.id_maquina === maquina);
  const totais = filtradas.reduce(somarRecebimentos, resumoVazio());
  $("totalFat").textContent = valorBRL(totais.pix_centavos + totais.moeda_centavos);
  $("pixFat").textContent = valorBRL(totais.pix_centavos);
  $("moedaFat").textContent = valorBRL(totais.moeda_centavos);
  const porPosto = new Map();
  for (const item of filtradas) {
    if (!porPosto.has(item.id_posto)) porPosto.set(item.id_posto, resumoVazio());
    somarRecebimentos(porPosto.get(item.id_posto), item);
  }
  tabelaFat("tabelaPostoFat", "Recebimentos por posto", ["Posto"],
    [...porPosto].map(([posto, valores]) => ({nomes:[posto], valores})));
  tabelaFat("tabelaMaquinaFat", "Recebimentos por máquina", ["Máquina", "Posto"],
    filtradas.map(item => ({nomes:[item.id_maquina, item.id_posto], valores:item})));
  const data = iso => iso.split("-").reverse().join("/");
  $("situacaoFat").textContent = `Período consultado: ${data(periodoFat.inicio)} a ${data(periodoFat.fim)}.` +
    (totais.registros ? "" : " Nenhum recebimento registrado neste filtro.");
  $("dadosFat").hidden = false;
}
async function consultarFat() {
  if (!chave) return;
  consultaFat?.abort();
  const controlador = new AbortController();
  consultaFat = controlador;
  const periodo = {inicio:$("inicioFat").value, fim:$("fimFat").value};
  periodoFat = null;
  $("dadosFat").hidden = true;
  $("postoFat").disabled = true; $("maquinaFat").disabled = true;
  $("situacaoFat").textContent = "Consultando recebimentos…";
  const timeout = setTimeout(() => controlador.abort(), 12000);
  try {
    const dados = await api("faturamento?" + new URLSearchParams(periodo), {signal:controlador.signal});
    if (consultaFat !== controlador) return;
    registrosFat = dados;
    periodoFat = periodo;
    opcoesFat("postoFat", "Todos os postos", registrosFat.map(item => item.id_posto));
    opcoesMaquinasFat();
    desenharFat();
  } catch (e) {
    if (consultaFat === controlador) $("situacaoFat").textContent =
      e.name === "AbortError" ? "Tempo de resposta do servidor excedido." : e.message;
  } finally {
    clearTimeout(timeout);
    if (consultaFat === controlador) {
      consultaFat = null;
      $("postoFat").disabled = !periodoFat; $("maquinaFat").disabled = !periodoFat;
    }
  }
}
async function sincronizar() {
  if (!chave || consulta) return;
  const controlador = new AbortController();
  consulta = controlador;
  const timeout = setTimeout(() => controlador.abort(), 12000);
  try {
    const dados = await api("maquinas", {signal:controlador.signal});
    if (consulta !== controlador) return;
    frota = dados; atual = true;
    $("aviso").textContent = ""; $("erroLogin").textContent = "";
    $("login").hidden = true; $("painel").hidden = false; $("sair").hidden = false; $("chave").value = "";
    $("sync").textContent = "Última consulta às " + new Date().toLocaleTimeString("pt-BR");
    desenhar();
  } catch (e) {
    if (consulta !== controlador) return;
    atual = false;
    const mensagem = e.name === "AbortError" ? "Tempo de resposta do servidor excedido." : e.message;
    if ($("painel").hidden) { chave = ""; $("erroLogin").textContent = mensagem; }
    else { $("aviso").textContent = "Sem atualização do servidor. Exibindo a última consulta. " + mensagem; desenhar(); }
  } finally {
    clearTimeout(timeout);
    if (consulta === controlador) consulta = null;
  }
}
function estadoDaMaquina(m) {
  return atual ? (m.online ? "Online" : "Sem comunicação") : "Dados anteriores";
}
function ponto(m) {
  const cor = atual ? (m.online ? " green pulse" : " offline pulse") : "";
  const indicador = el("i", undefined, "dot" + cor);
  indicador.setAttribute("aria-hidden", "true");
  return indicador;
}
function bloco(titulo) {
  const sec = el("section", undefined, "block");
  sec.append(el("h3", titulo));
  return sec;
}
function desenhar() {
  const online = frota.filter(m => m.online).length;
  $("total").textContent = frota.length; $("online").textContent = online; $("offline").textContent = frota.length-online;
  const busca = $("busca").value.trim().toLocaleLowerCase();
  const visiveis = frota.filter(m => (filtro === "todas" || (filtro === "online") === m.online) &&
    [m.id_maquina,m.id_cliente,...m.rotulos].join(" ").toLocaleLowerCase().includes(busca));
  const m = visiveis.find(item => item.id_maquina === selecionada) || visiveis[0];
  selecionada = m?.id_maquina;
  $("lista").replaceChildren(...visiveis.map(item => {
    const ativo = item.id_maquina === selecionada;
    const b = botao("", () => { selecionada = item.id_maquina; desenhar(); }, "machine" + (ativo ? " active" : ""));
    b.setAttribute("aria-pressed", String(ativo));
    const nome = el("span", item.id_maquina, "machine-name");
    nome.append(el("small", item.id_cliente));
    if (item.rotulos.length) {
      const rotulos = el("span", undefined, "machine-tags");
      rotulos.append(...item.rotulos.map(rotulo => el("span", rotulo, "tag")));
      nome.append(rotulos);
    }
    b.append(ponto(item), nome, el("span", estadoDaMaquina(item), "machine-state"));
    return b;
  }));
  const d = $("detalhe");
  d.replaceChildren();
  if (!m) { d.append(el("p", frota.length ? "Nenhuma máquina corresponde ao filtro." : "Nenhuma máquina cadastrada.")); return; }
  const cab = el("div",undefined,"row detail-heading"), status = el("span",undefined,"status");
  status.append(ponto(m), estadoDaMaquina(m));
  cab.append(el("h2",m.id_maquina),status);
  const fatos = el("div",undefined,"facts");
  fatos.append(el("span","Cliente · " + (m.id_cliente || "Sem posto")),el("span","Ciclo · " + (m.tempo_segundos ?? "—") + " s"));
  if (!m.habilitada) fatos.append(el("span","Máquina desabilitada"));
  d.append(cab,fatos,el("p",m.ultimo_contato ? "Último contato em " + formatar(m.ultimo_contato) : "Aguardando o primeiro contato autenticado."));
  const tags = bloco("Rótulos"), linha = el("div",undefined,"row"), editar = comIcone(botao("Editar",()=>abrir(m,"rotulos"),"quiet"),"rotulos");
  editar.disabled = !atual; linha.append(tags.firstChild,editar); tags.append(linha);
  const chips = el("div",undefined,"tags");
  chips.append(...m.rotulos.map(t => el("span",t,"tag")));
  if (!m.rotulos.length) chips.append(el("small","Nenhum rótulo"));
  tags.append(chips); d.append(tags);
  const op = bloco("Comandos"), botoes = el("div",undefined,"actions");
  for (const tipo of ["liberar","renovar","reiniciar","atualizar"]) {
    const b = comIcone(botao(nomes[tipo],()=>abrir(m,tipo)),tipo);
    b.disabled = !atual || !m.habilitada || (tipo !== "renovar" && !m.online) || (["reiniciar","atualizar"].includes(tipo) && !m.firmware);
    botoes.append(b);
  }
  op.append(botoes);
  if (m.online && !m.firmware) op.append(el("p","Reinício e atualização exigem a primeira instalação do firmware do painel via USB.","empty"));
  d.append(op);
  const hist = bloco("Últimas operações");
  if (!m.historico.length) hist.append(el("p","Nenhum comando solicitado pelo painel.","empty"));
  for (const h of m.historico) {
    const entrada = el("div",undefined,"history"), row = el("div",undefined,"row");
    row.append(el("strong",nomes[h.tipo]),el("span",estados[h.estado] || h.estado,"state"));
    entrada.append(row,el("small",formatar(h.criado_em)));
    if (atual && h.tipo === "reiniciar" && h.estado === "pendente") {
      entrada.append(botao(nomes.cancelar, () => abrir(m, "cancelar", h.id), "quiet"));
    }
    if (h.detalhe) entrada.append(el("small",h.detalhe));
    hist.append(entrada);
  }
  d.append(hist);
}
function abrir(m,tipo,id = crypto.randomUUID()) {
  edicao = {maquina:m.id_maquina,tipo,id};
  $("titulo").textContent = nomes[tipo];
  const notas = {liberar:"Liberar um ciclo de " + m.tempo_segundos + " segundos", renovar:"Substituir o pedido Pix do caixa", reiniciar:"Reiniciar quando o atendimento terminar", atualizar:"Instalar o arquivo e reiniciar após a verificação", rotulos:"Salvar as anotações desta máquina", cancelar:"Retirar o pedido de reinício da fila"};
  $("orientacao").textContent = notas[tipo] + " · " + m.id_maquina;
  $("campoRotulos").hidden = tipo !== "rotulos"; $("campoImagem").hidden = tipo !== "atualizar";
  $("rotulos").value = m.rotulos.join(", "); $("arquivo").value = ""; $("arquivo").required = tipo === "atualizar";
  $("confirmar").textContent = tipo === "rotulos" ? "Salvar rótulos" : "Confirmar";
  $("erroModal").textContent = ""; $("modal").showModal();
}
$("editor").onsubmit = async e => {
  e.preventDefault();
  const {maquina,tipo,id} = edicao;
  $("confirmar").disabled = true; $("fechar").disabled = true;
  try {
    const path = encodeURIComponent(maquina);
    if (tipo === "rotulos") {
      const rotulos = $("rotulos").value.split(",").map(s=>s.trim()).filter(Boolean);
      await api(path+"/rotulos",{method:"PUT",headers:{"Content-Type":"application/json"},body:JSON.stringify({rotulos})});
    } else if (tipo === "cancelar") {
      await api(path+"/reinicios/"+id+"/cancelamento",{method:"PUT"});
    } else {
      await api(path+"/acoes/"+tipo+"/"+id,{method:"PUT",body:tipo === "atualizar" ? $("arquivo").files[0] : null});
    }
    $("modal").close();
    consulta?.abort(); consulta = null; await sincronizar();
  } catch (e) { $("erroModal").textContent = e.message; }
  finally { $("confirmar").disabled = false; $("fechar").disabled = false; }
};
$("modal").oncancel = e => { if ($("confirmar").disabled) e.preventDefault(); };
$("fechar").onclick = () => $("modal").close();
for (const t of ["Manutenção","Wi-Fi desligado","Somente moedas"]) {
  $("sugestoes").append(botao(t, () => {
    const atuais = $("rotulos").value.split(",").map(s=>s.trim()).filter(Boolean);
    $("rotulos").value = [...new Set([...atuais,t])].join(", ");
  }));
}
document.querySelectorAll("[data-filtro]").forEach(b => b.onclick = () => {
  filtro = b.dataset.filtro;
  document.querySelectorAll("[data-filtro]").forEach(f => f.setAttribute("aria-pressed",String(f === b)));
  desenhar();
});
$("acesso").onsubmit = e => { e.preventDefault(); if (!consulta) { chave = $("chave").value.trim(); sincronizar(); } };
$("refresh").onclick = sincronizar; $("sair").onclick = sair; $("busca").oninput = desenhar;
$("menuMaquinas").onclick = () => abrirVista(false);
$("menuFaturamento").onclick = () => {
  abrirVista(true);
  if (!$("inicioFat").value && !$("fimFat").value) iniciarDatasFat();
  if (!periodoFat && !consultaFat && $("filtrosFaturamento").checkValidity()) consultarFat();
};
$("filtrosFaturamento").onsubmit = e => { e.preventDefault(); consultarFat(); };
$("postoFat").onchange = () => { opcoesMaquinasFat(); desenharFat(); };
$("maquinaFat").onchange = desenharFat;
setInterval(() => { if (!document.hidden) sincronizar(); }, INTERVALO_CONSULTA);
setInterval(() => {
  if (document.hidden || $("vistaMaquinas").hidden) return;
  const emAndamento = frota.some(m => m.historico.some(h =>
    (h.tipo === "reiniciar" || h.tipo === "atualizar") &&
    (h.estado === "pendente" || h.estado === "executando")));
  if (emAndamento) sincronizar();
}, INTERVALO_MANUTENCAO);

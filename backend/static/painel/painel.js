"use strict";
const $ = id => document.getElementById(id);
const INTERVALO_CONSULTA = 10 * 60 * 1000;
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
const nomes = {liberar:"Liberar serviço", renovar:"Renovar QR Pix", reiniciar:"Reiniciar ESP32", atualizar:"Atualizar firmware", rotulos:"Editar rótulos"};
const icones = {liberar:"▶", renovar:"↻", reiniciar:"⏻", atualizar:"↑", rotulos:"✎"};
const estados = {pendente:"Na fila", reservado:"Reservado pela máquina", concluido:"Concluído", executando:"Em andamento", incerto:"Sem confirmação", expirado:"Expirado", falhou:"Falhou", reagendado:"Nova tentativa agendada"};
let chave = "", frota = [], selecionada, filtro = "todas", atual = false, consulta, edicao;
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
  chave = ""; frota = []; selecionada = null; atual = false;
  $("modal").close(); $("login").hidden = false; $("painel").hidden = true;
  $("sair").hidden = true; $("chave").value = ""; $("lista").replaceChildren(); $("detalhe").replaceChildren();
}
async function api(caminho, op = {}) {
  const r = await fetch("/api/painel/" + caminho, {...op, cache:"no-store", headers:{...op.headers, Authorization:"Bearer " + chave}});
  if (!r.ok) {
    const dados = await r.json().catch(() => ({}));
    const msg = typeof dados.detail === "string" ? dados.detail : "Dados inválidos ou serviço indisponível.";
    if (r.status === 401) { sair(); $("erroLogin").textContent = msg; }
    throw Error(msg);
  }
  return r.status === 204 ? null : r.json();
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
    if (h.detalhe) entrada.append(el("small",h.detalhe));
    hist.append(entrada);
  }
  d.append(hist);
}
function abrir(m,tipo) {
  edicao = {maquina:m.id_maquina,tipo,id:crypto.randomUUID()};
  $("titulo").textContent = nomes[tipo];
  const notas = {liberar:"Liberar um ciclo de " + m.tempo_segundos + " segundos", renovar:"Substituir o pedido Pix do caixa", reiniciar:"Reiniciar quando o atendimento terminar", atualizar:"Instalar o arquivo e reiniciar após a verificação", rotulos:"Salvar as anotações desta máquina"};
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
setInterval(() => { if (!document.hidden) sincronizar(); }, INTERVALO_CONSULTA);

// Catalogozera – anúncios vendidos (instalar só no perfil "João" do Chrome, onde Facebook e OLX estão logados).
//
// A cada minuto pergunta ao servidor do PC (server.py, http://localhost:8796) se há tarefa:
//   • "listar": lê "Seus anúncios" do Facebook Marketplace e "Meus anúncios" da OLX e manda a lista;
//   • "executar": remove UM anúncio que você já confirmou no painel do catálogo
//       Facebook → "Marcar como vendido";  OLX → "Excluir".
// Nada é removido sem a confirmação no painel: o servidor só manda "executar" depois dela.
// As páginas abrem numa janela pequena, sem roubar o foco, e fecham no fim.

const API = "http://localhost:8796";
// só os anúncios ativos (filtro Status > Disponível e em estoque da própria página)
const URL_FB = "https://www.facebook.com/marketplace/you/selling?state=LIVE&status%5B0%5D=IN_STOCK";
const URL_OLX = "https://conta.olx.com.br/anuncios/publicados";

chrome.runtime.onInstalled.addListener(armar);
chrome.runtime.onStartup.addListener(armar);
chrome.alarms.onAlarm.addListener(a => { if (a.name === "tick") tick(); });
function armar() { chrome.alarms.create("tick", { periodInMinutes: 1 }); tick(); }
armar();

// O servidor abre este perfil do Chrome sozinho quando há trabalho e a extensão está quieta (às vezes numa
// janela com /acordar): já acordou, então fecha essa janela.
async function fecharJanelaAcordar() {
  const abas = await chrome.tabs.query({ url: ["http://localhost/acordar*", "http://127.0.0.1/acordar*"] }).catch(() => []);
  for (const t of abas) await chrome.tabs.remove(t.id).catch(() => {});
}

let ocupado = false;
async function tick() {
  if (ocupado) return;
  ocupado = true;
  try {
    await fecharJanelaAcordar();
    for (let volta = 0; volta < 20; volta++) {          // depois de uma tarefa, já pega a próxima
      let tarefa;
      try { tarefa = (await (await fetch(API + "/api/tarefa", { cache: "no-store" })).json()).tarefa; }
      catch (e) { return; }                              // servidor do PC desligado
      if (!tarefa) return;
      if (tarefa.tipo === "listar") await listar(tarefa);
      else if (tarefa.tipo === "executar") await executar(tarefa);
      else return;
    }
  } finally { ocupado = false; }
}

async function enviar(caminho, corpo) {
  try {
    await fetch(API + caminho, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(corpo) });
  } catch (e) { console.warn("[catalogozera] servidor fora do ar", e); }
}

// Facebook: a lista "Seus anúncios" só carrega o resto rolando com a janela VISÍVEL. Em vez disso, usa a
// busca da própria página ("Pesquisar seus classificados") com as palavras do nome do jogo, que o
// servidor manda em tarefa.buscas — o Facebook devolve só os anúncios com essas palavras.
async function listar(tarefa) {
  const res = {};
  const buscas = (tarefa && tarefa.buscas) || [];
  try { res.fb = buscas.length ? await naPagina(URL_FB, pgFbBuscar, [buscas]) : await naPagina(URL_FB, pgFbListar, []); }
  catch (e) { res.erroFb = String(e.message || e); }
  try { res.olx = await naPagina(URL_OLX, pgOlxListar, []); } catch (e) { res.erroOlx = String(e.message || e); }
  await enviar("/api/anuncios", res);
}

async function executar(t) {
  let r;
  try {
    r = t.plat === "fb" ? await naPagina(URL_FB + "&title_search=" + encodeURIComponent(t.anuncio.titulo || ""), pgFbVender, [t.anuncio])
                        : await naPagina(URL_OLX, pgOlxExcluir, [t.anuncio]);
  } catch (e) { r = { ok: false, erro: String(e.message || e) }; }
  await enviar("/api/resultado", { venda: t.venda, i: t.i, ok: !!(r && r.ok), erro: (r && r.erro) || "" });
}

// Abre a página numa janela própria (sem roubar o foco), roda a função lá dentro e fecha a janela.
async function naPagina(url, func, args) {
  const naFrente = false;
  let antes = null;
  try { antes = await chrome.windows.getLastFocused(); } catch (e) {}
  const win = await chrome.windows.create({ url, focused: naFrente, width: 1100, height: 900, left: 40, top: 40 });
  const tabId = win.tabs[0].id;
  try {
    return await rodarNaAba(tabId, func, args);
  } finally {
    await chrome.windows.remove(win.id).catch(() => {});
    if (naFrente && antes && antes.focused) chrome.windows.update(antes.id, { focused: true }).catch(() => {});
  }
}

async function rodarNaAba(tabId, func, args) {
  {
    await new Promise((ok, erro) => {
      const fim = setTimeout(() => { chrome.tabs.onUpdated.removeListener(ouvir); erro(new Error("a página não carregou")); }, 60000);
      function ouvir(id, info) { if (id === tabId && info.status === "complete") { clearTimeout(fim); chrome.tabs.onUpdated.removeListener(ouvir); ok(); } }
      chrome.tabs.onUpdated.addListener(ouvir);
    });
    const tab = await chrome.tabs.get(tabId);
    if (/login|checkpoint|entrar/i.test(tab.url || "")) throw new Error("não está logado nesse perfil do Chrome");
    const [{ result }] = await Promise.race([
      chrome.scripting.executeScript({ target: { tabId }, func, args }),
      new Promise((_, erro) => setTimeout(() => erro(new Error("demorou demais")), 150000)),
    ]);
    if (result && result.erroPagina) throw new Error(result.erroPagina);
    return result;
  }
}

// ============================================================================ funções que rodam NA página
// (não podem usar nada de fora: cada uma traz seus ajudantes)

async function pgFbListar() {
  const esperar = ms => new Promise(r => setTimeout(r, ms));
  const botoes = () => [...document.querySelectorAll('[aria-label^="Marcar como vendido "],[aria-label^="Marcar como disponível "]')];
  for (let i = 0; i < 30 && !botoes().length; i++) await esperar(1000);
  if (!botoes().length) {
    if (/Seus classificados|Nenhum classificado|ainda não/i.test(document.body.innerText)) return [];
    return { erroPagina: "não achei a lista de anúncios do Facebook" };
  }
  let n = -1, parado = 0;
  while (parado < 4 && n < 400) {                       // rola até a lista parar de crescer
    const bs = botoes();
    if (bs.length) bs[bs.length - 1].scrollIntoView({ block: "end" });
    window.scrollTo(0, document.body.scrollHeight);
    await esperar(2000);
    const k = botoes().length;
    if (k === n) parado++; else { parado = 0; n = k; }
  }
  const vistos = new Set(), lista = [];
  for (const b of botoes()) {
    const rotulo = b.getAttribute("aria-label");
    const vendido = rotulo.startsWith("Marcar como disponível ");
    const titulo = rotulo.replace(/^Marcar como (vendido|disponível) /, "").trim();
    let card = b;
    for (let i = 0; i < 14 && card.parentElement; i++) { card = card.parentElement; if (/R\$/.test(card.innerText) && card.innerText.includes(titulo)) break; }
    const preco = (card.innerText.match(/R\$\s?[\d.,]+/) || [""])[0];
    const link = [...card.querySelectorAll("a[href]")].map(a => a.href).find(h => /\/marketplace\/item\/\d+/.test(h));
    const num = link && link.match(/\/marketplace\/item\/(\d+)/)[1];
    const id = num ? "fb" + num : "fbt:" + titulo + "|" + preco;
    if (vistos.has(id)) continue;
    vistos.add(id);
    lista.push({ id, titulo, preco, vendido, url: num ? "https://www.facebook.com/marketplace/item/" + num + "/" : "" });
  }
  return lista;
}

// Pesquisa cada palavra na busca "Pesquisar seus classificados" e junta os anúncios achados.
async function pgFbBuscar(buscas) {
  const esperar = ms => new Promise(r => setTimeout(r, ms));
  const campo = () => document.querySelector('input[aria-label="Pesquisar seus classificados"]');
  const botoes = () => [...document.querySelectorAll('[aria-label^="Marcar como vendido "],[aria-label^="Marcar como disponível "]')];
  for (let i = 0; i < 30 && !campo(); i++) await esperar(1000);
  if (!campo()) return { erroPagina: "não achei a busca de \"Seus anúncios\" do Facebook" };
  const setValor = Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, "value").set;
  const lidos = new Map();
  for (const q of buscas.slice(0, 25)) {
    const inp = campo();
    inp.focus();
    setValor.call(inp, q);
    inp.dispatchEvent(new Event("input", { bubbles: true }));
    // espera o resultado estabilizar (mesma quantidade de anúncios por 2 leituras seguidas)
    let ant = -1, igual = 0;
    await esperar(1500);
    for (let i = 0; i < 12 && igual < 2; i++) { await esperar(700); const n = botoes().length; if (n === ant) igual++; else { igual = 0; ant = n; } }
    for (const b of botoes()) {
      const rotulo = b.getAttribute("aria-label");
      const titulo = rotulo.replace(/^Marcar como (vendido|disponível) /, "").trim();
      let card = b;
      for (let i = 0; i < 14 && card.parentElement; i++) { card = card.parentElement; if (/R\$/.test(card.innerText) && card.innerText.includes(titulo)) break; }
      const preco = (card.innerText.match(/R\$\s?[\d.,]+/) || [""])[0];
      const id = "fbt:" + titulo + "|" + preco;
      if (!lidos.has(id)) lidos.set(id, { id, titulo, preco, vendido: rotulo.startsWith("Marcar como disponível "), url: "" });
    }
  }
  return [...lidos.values()];
}

async function pgFbVender(an) {
  const esperar = ms => new Promise(r => setTimeout(r, ms));
  const visivel = e => !!(e && e.getClientRects().length);
  const txt = e => ((e.getAttribute && e.getAttribute("aria-label")) || e.innerText || "").trim();
  const acharBotao = prefixo => {
    const bs = [...document.querySelectorAll('[aria-label="' + prefixo + an.titulo.replace(/"/g, '\\"') + '"]')];
    if (bs.length < 2 || !an.id.startsWith("fb") || an.id.startsWith("fbt:")) return bs[0];
    const num = an.id.slice(2);   // títulos repetidos: escolhe pelo link do anúncio
    return bs.find(b => { let c = b; for (let i = 0; i < 14 && c.parentElement; i++) { c = c.parentElement; if (c.querySelector('a[href*="/marketplace/item/' + num + '"]')) return true; } return false; }) || null;
  };
  // espera a lista e rola até achar o anúncio
  let bt = null;
  for (let i = 0; i < 40 && !bt; i++) {
    bt = acharBotao("Marcar como vendido ");
    if (!bt) {
      if (acharBotao("Marcar como disponível ")) return { ok: true, erro: "já estava marcado como vendido" };
      window.scrollTo(0, document.body.scrollHeight);
      await esperar(1500);
    }
  }
  if (!bt) return { ok: false, erro: "não achei esse anúncio ativo no Facebook (já vendido, apagado ou mudou o título?)" };
  const seletorVendido = '[aria-label="Marcar como vendido ' + an.titulo.replace(/"/g, '\\"') + '"]';
  const ativosAntes = document.querySelectorAll(seletorVendido).length;
  const antes = new Set([...document.querySelectorAll('[role="dialog"]')].filter(visivel));
  bt.scrollIntoView({ block: "center" });
  await esperar(500);
  bt.click();
  // perguntas que o Facebook pode fazer depois (quem comprou etc.): responde "fora do Facebook"/pula
  for (let passo = 0; passo < 6; passo++) {
    await esperar(1800);
    const dlg = [...document.querySelectorAll('[role="dialog"]')].filter(d => visivel(d) && !antes.has(d)).pop();
    if (!dlg) break;
    const opcao = [...dlg.querySelectorAll('[role="radio"],[role="option"],[role="button"],[role="listitem"],label')]
      .find(e => visivel(e) && txt(e).length < 90 && /(fora do facebook|outra pessoa|outro lugar|prefiro n[aã]o|n[aã]o sei|ningu[eé]m)/i.test(txt(e)));
    if (opcao && opcao.getAttribute("aria-checked") !== "true") { opcao.click(); await esperar(700); }
    const bts = [...dlg.querySelectorAll('[role="button"],button')].filter(visivel);
    const prox = bts.find(b => /^(Pular|Agora n[aã]o|Ignorar)$/i.test(txt(b)))
      || bts.find(b => /^(Avançar|Próximo|Concluir|Confirmar|Enviar|Marcar como vendido|OK|Feito)$/i.test(txt(b)))
      || bts.find(b => /^Fechar$/i.test(txt(b)));
    if (!prox) break;
    prox.click();
  }
  // confere: o botão virou "Marcar como disponível" ou o anúncio saiu da lista de ativos (filtro da página)
  for (let i = 0; i < 10; i++) {
    await esperar(1000);
    if (acharBotao("Marcar como disponível ")) return { ok: true };
    if (document.querySelectorAll(seletorVendido).length < ativosAntes) return { ok: true };
  }
  return { ok: false, erro: "cliquei em Marcar como vendido mas não consegui confirmar — confira no Facebook" };
}

async function pgOlxListar() {
  const esperar = ms => new Promise(r => setTimeout(r, ms));
  const excluir = () => [...document.querySelectorAll("button,a")].filter(b => b.textContent.trim() === "Excluir");
  for (let i = 0; i < 30 && !excluir().length; i++) {
    await esperar(1000);
    if (/Publicados\s*\(\s*0\s*\)/.test(document.body.innerText) && i > 8) return [];
  }
  if (!excluir().length) return { erroPagina: "não achei a lista de anúncios da OLX" };
  let n = -1, parado = 0;
  while (parado < 3 && n < 400) {
    window.scrollTo(0, document.body.scrollHeight);
    await esperar(1500);
    const k = excluir().length;
    if (k === n) parado++; else { parado = 0; n = k; }
  }
  const lista = [], vistos = new Set();
  for (const b of excluir()) {
    let card = b;
    for (let i = 0; i < 12 && card.parentElement; i++) { card = card.parentElement; if (card.querySelector('a[href*="/vi/"]') && /R\$/.test(card.innerText)) break; }
    const links = [...card.querySelectorAll('a[href*="/vi/"]')];
    const m = links.length && links[0].href.match(/\/vi\/(\d+)/);
    if (!m || vistos.has(m[1])) continue;
    vistos.add(m[1]);
    const titulo = (links.map(a => a.innerText.trim()).find(t => t.length > 2) ||
      [...card.querySelectorAll("h2,h3,h4,span")].map(e => e.innerText.trim()).find(t => t.length > 3 && !/^R\$|PUBLICADO|visita/i.test(t)) || "").slice(0, 200);
    const preco = (card.innerText.match(/R\$\s?[\d.,]+/) || [""])[0];
    lista.push({ id: m[1], titulo, preco, url: "https://www.olx.com.br/vi/" + m[1] });
  }
  return lista;
}

async function pgOlxExcluir(an) {
  const esperar = ms => new Promise(r => setTimeout(r, ms));
  const visivel = e => !!(e && e.getClientRects().length);
  const txt = e => (e.innerText || e.textContent || "").trim();
  const card = () => {
    const a = document.querySelector('a[href*="/vi/' + an.id + '"]');
    if (!a) return null;
    let c = a;
    for (let i = 0; i < 12 && c.parentElement; i++) { c = c.parentElement; if ([...c.querySelectorAll("button,a")].some(b => b.textContent.trim() === "Excluir")) return c; }
    return null;
  };
  let c = null;
  for (let i = 0; i < 40 && !c; i++) {
    c = card();
    if (!c) { window.scrollTo(0, document.body.scrollHeight); await esperar(1200); }
  }
  if (!c) return { ok: false, erro: "não achei o anúncio na OLX (já foi excluído ou vendido?)" };
  const bt = [...c.querySelectorAll("button,a")].find(b => b.textContent.trim() === "Excluir");
  // janelas que já estavam abertas (ex.: o tutorial "Passo 1 de 3" da OLX) não são a de excluir
  const dialogos = () => [...document.querySelectorAll('[role="dialog"],[aria-modal="true"],.olx-modal,[class*="modal"]')].filter(visivel);
  const antes = new Set(dialogos());
  bt.scrollIntoView({ block: "center" });
  await esperar(500);
  bt.click();
  // janela da OLX: motivo da exclusão + confirmar
  let respondeu = false;
  for (let passo = 0; passo < 5; passo++) {
    await esperar(1800);
    const dlg = dialogos().filter(d => !antes.has(d) && ![...antes].some(a => a.contains(d))).pop();
    if (!dlg) break;
    const opcoes = [...dlg.querySelectorAll('input[type="radio"],[role="radio"],label')].filter(visivel);
    const motivo = opcoes.find(e => /(outro (lugar|meio|site|canal)|fora da olx|em outro)/i.test(txt(e.closest("label") || e)))
      || opcoes.find(e => /vendi/i.test(txt(e.closest("label") || e)) && !/pela olx|na olx/i.test(txt(e.closest("label") || e)));
    if (motivo) { (motivo.closest("label") || motivo).click(); respondeu = true; await esperar(700); }
    else if (opcoes.length && !respondeu) return { ok: false, erro: "a OLX pediu um motivo que eu não reconheci — exclua por lá" };
    const bts = [...dlg.querySelectorAll("button")].filter(b => visivel(b) && !b.disabled);
    const conf = bts.find(b => /^(Excluir|Excluir anúncio|Confirmar|Confirmar exclusão|Continuar|Enviar)$/i.test(txt(b)));
    if (!conf) break;
    conf.click();
  }
  // confere: o anúncio sumiu da lista de publicados
  for (let i = 0; i < 8; i++) {
    await esperar(1500);
    if (!document.querySelector('a[href*="/vi/' + an.id + '"]')) return { ok: true };
  }
  return { ok: false, erro: "cliquei em Excluir mas o anúncio continua na lista — confira na OLX" };
}

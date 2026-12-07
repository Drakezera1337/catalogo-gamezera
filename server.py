"""
Catalogozera - servidor local (vendas do painel -> Gestão e anúncios do Facebook/OLX).

Fluxo
-----
1. No painel do catálogo (admin.html, GitHub Pages) você toca em "💰 Vendeu" num jogo e preenche a venda.
   O painel desconta 1 unidade no jogos.json e grava a venda em vendas.json num Gist secreto
   ("Catalogozera – vendas"), achado pela descrição com o token do painel (escopos public_repo + gist).
2. Este servidor lê o Gist a cada 30 s e lança cada venda nova na Gestão
   (Gestao/dist/GestaoVendas/gestao_vendas.db, mesmo banco do GestaoVendas.exe), uma vez só.
3. Se era a última unidade, pede para a extensão do Chrome (pasta extensao/, perfil "João") listar os
   anúncios do Facebook Marketplace e da OLX, e acha os que parecem ser do jogo. A lista vai para
   status.json no Gist e o painel mostra para você CONFIRMAR quais remover (nada é removido sem isso).
4. Confirmado, a extensão marca como vendido no Facebook e exclui na OLX (a OLX fica de fora quando a
   venda foi pelo OLX Pay: o anúncio já foi encerrado pela própria OLX).

Sem console (pythonw.exe, atalho "Catalogozera (servidor)" na pasta Inicializar): mensagens e erros
vão para server.log. iniciar.bat abre com janela; parar.bat para.

Fora do git: servidor.json (token/gist), estado.json (o que já foi feito), server.log.
"""
import json
import os
import re
import sqlite3
import subprocess
import sys
import threading
import time
import unicodedata
import urllib.error
import urllib.parse
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

PORT = int(os.environ.get("CATALOGOZERA_PORT", "8796"))
BASE_DIR = os.path.dirname(os.path.abspath(__file__))
CFG = os.path.join(BASE_DIR, "servidor.json")      # token + id do Gist (fora do git)
ESTADO = os.path.join(BASE_DIR, "estado.json")     # vendas já lançadas / anúncios (fora do git)
GESTAO_DB = r"D:\Loja\Programa\Gestao\dist\GestaoVendas\gestao_vendas.db"
ABRIR_GESTAO = r"D:\Loja\Programa\Gestao\abrir_gestao.py"
GIST_API = "https://api.github.com/gists"
GIST_DESCRICAO = "Catalogozera – vendas"
ORIGENS = ["OlxPay", "OLX", "Facebook", "Tráfego pago", "Marketplace (grátis)", "Instagram / WhatsApp",
           "Indicação", "Cliente antigo", "Troca", "Outro"]  # igual ao ORIGENS do gestao_vendas.py
SITE_PAINEL = "https://drakezera1337.github.io/catalogo-gamezera/admin.html"
LER_S = 30                  # intervalo de leitura do Gist
LISTA_VALE_S = 10 * 60      # lista de anúncios mais velha que isso é pedida de novo
LISTAR_TIMEOUT_S = 4 * 60   # extensão pegou a tarefa "listar" e não respondeu: pode pedir de novo
EXEC_TIMEOUT_S = 3 * 60
DIAS_VENDAS = 45            # vendas mais antigas que isso não são mais olhadas
CHROME_EXE = next((c for c in (os.path.expandvars(r"%ProgramFiles%\Google\Chrome\Application\chrome.exe"),
                               os.path.expandvars(r"%ProgramFiles(x86)%\Google\Chrome\Application\chrome.exe"),
                               os.path.expandvars(r"%LOCALAPPDATA%\Google\Chrome\Application\chrome.exe"))
                   if os.path.exists(c)), "")
PASTA_EXTENSAO = os.path.join(BASE_DIR, "extensao")

_lock = threading.RLock()
_acordar = threading.Event()
_mem = {"etag": None, "vendas": [], "status_txt": None, "status_em": 0, "ping": 0,
        "listar_pedido": 0, "exec": None, "erro_gist": "", "acordar": {"n": 0, "ultimo": 0}}


# --------------------------------------------------------------------------- arquivos locais
def _ler(caminho, padrao):
    try:
        with open(caminho, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return padrao


def _gravar(caminho, dados):
    tmp = caminho + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(dados, f, ensure_ascii=False, indent=1)
    os.replace(tmp, caminho)


def ler_cfg():
    return _ler(CFG, {})


def ler_estado():
    e = _ler(ESTADO, {})
    e.setdefault("vendas", {})
    e.setdefault("anuncios", {})
    return e


# --------------------------------------------------------------------------- GitHub / Gist
def _api(metodo, url, token, corpo=None, etag=None):
    # limite da API (5.000/h, dividido com os outros apps da conta): espera a liberação em vez de insistir
    if time.time() < _mem.get("limite_ate", 0):
        raise RuntimeError("limite da API do GitHub atingido; volto às "
                           + time.strftime("%H:%M", time.localtime(_mem["limite_ate"])))
    dados = json.dumps(corpo).encode("utf-8") if corpo is not None else None
    req = urllib.request.Request(url, data=dados, method=metodo, headers={
        "Authorization": "Bearer " + token, "Accept": "application/vnd.github+json",
        "User-Agent": "Catalogozera-servidor", **({"Content-Type": "application/json"} if dados else {}),
        **({"If-None-Match": etag} if etag else {})})
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            return r.status, json.loads(r.read().decode("utf-8") or "null"), r.headers.get("ETag"), r.headers
    except urllib.error.HTTPError as e:
        if e.code == 304:
            return 304, None, etag, e.headers
        if e.code in (403, 429) and (e.headers.get("X-RateLimit-Remaining") == "0" or e.headers.get("Retry-After")):
            try:
                ate = float(e.headers.get("X-RateLimit-Reset") or 0) or time.time() + float(e.headers.get("Retry-After") or 60)
            except ValueError:
                ate = time.time() + 15 * 60
            _mem["limite_ate"] = min(ate + 5, time.time() + 3600)
            print(f"[gist] limite da API do GitHub atingido (a conta inteira); espero até "
                  f"{time.strftime('%H:%M', time.localtime(_mem['limite_ate']))}")
            raise RuntimeError("limite da API do GitHub atingido") from None
        try:
            msg = json.loads(e.read().decode("utf-8")).get("message")
        except Exception:  # noqa: BLE001
            msg = e.reason
        raise RuntimeError(f"GitHub {e.code}: {msg}") from None


def achar_ou_criar_gist(token):
    """Acha o Gist pela descrição (o painel faz igual); cria se não existir."""
    for pagina in range(1, 6):
        _, lista, _, _ = _api("GET", f"{GIST_API}?per_page=100&page={pagina}", token)
        for g in lista or []:
            if g.get("description") == GIST_DESCRICAO:
                return g["id"]
        if not lista or len(lista) < 100:
            break
    _, g, _, _ = _api("POST", GIST_API, token, {"description": GIST_DESCRICAO, "public": False, "files": {
        "vendas.json": {"content": json.dumps({"vendas": []}, indent=1)},
        "status.json": {"content": json.dumps({"vendas": {}}, indent=1)}}})
    return g["id"]


def conectar(token):
    token = (token or "").strip()
    if not token:
        raise RuntimeError("token vazio")
    st, _, _, h = _api("GET", "https://api.github.com/user", token)
    escopos = [s.strip() for s in (h.get("X-OAuth-Scopes") or "").split(",") if s.strip()]
    if escopos and "gist" not in escopos:
        raise RuntimeError("o token não tem a permissão 'gist'")
    gid = achar_ou_criar_gist(token)
    with _lock:
        cfg = ler_cfg()
        cfg.update({"token": token, "gistId": gid})
        _gravar(CFG, cfg)
        _mem["etag"] = None
        _mem["status_txt"] = None
    print(f"[gist] conectado ({gid})")
    _acordar.set()
    return gid


def ler_gist():
    """Devolve (vendas, mudou). Usa ETag para não gastar a cota."""
    cfg = ler_cfg()
    if not cfg.get("token") or not cfg.get("gistId"):
        return None, False
    st, g, etag, _ = _api("GET", f"{GIST_API}/{cfg['gistId']}", cfg["token"], etag=_mem["etag"])
    if st == 304:
        return _mem["vendas"], False
    _mem["etag"] = etag
    arq = (g.get("files") or {}).get("vendas.json") or {}
    txt = arq.get("content") or ""
    if arq.get("truncated") and arq.get("raw_url"):
        with urllib.request.urlopen(urllib.request.Request(arq["raw_url"], headers={"User-Agent": "Catalogozera"}), timeout=30) as r:
            txt = r.read().decode("utf-8")
    try:
        vendas = (json.loads(txt or "{}") or {}).get("vendas") or []
    except ValueError:
        vendas = []
    st_txt = ((g.get("files") or {}).get("status.json") or {}).get("content")
    if _mem["status_txt"] is None and st_txt:
        _mem["status_txt"] = st_txt
    _mem["vendas"] = [v for v in vendas if isinstance(v, dict) and v.get("id")]
    return _mem["vendas"], True


def gravar_status(status):
    cfg = ler_cfg()
    if not cfg.get("token") or not cfg.get("gistId"):
        return
    txt = json.dumps(status, ensure_ascii=False, indent=1)
    chave = json.dumps({k: v for k, v in status.items() if k != "servidor"}, ensure_ascii=False, sort_keys=True)
    # sem mudança: só renova o "servidor online" a cada 5 min (para o painel saber que o PC está ligado)
    if chave == _mem.get("status_chave") and time.time() - _mem["status_em"] < 5 * 60:
        return
    _api("PATCH", f"{GIST_API}/{cfg['gistId']}", cfg["token"], {"files": {"status.json": {"content": txt}}})
    _mem["status_chave"] = chave
    _mem["status_txt"] = txt
    _mem["status_em"] = time.time()
    # o PATCH muda o ETag do Gist: a próxima leitura baixa de novo (barato) e segue
    _mem["etag"] = None


# --------------------------------------------------------------------------- Gestão
CAMPOS_PAG = ("cartao", "pix", "dinheiro")


def _num(v):
    try:
        return round(float(str(v).replace(",", ".")), 2) if v not in (None, "") else 0.0
    except ValueError:
        return 0.0


def montar_linha(venda):
    """Venda do painel -> colunas da Gestão (mesmo formato das vendas de jogo lançadas à mão)."""
    g = venda.get("gestao") or {}
    nome = str((venda.get("jogo") or {}).get("nome") or "").strip()
    if not nome:
        raise ValueError("venda sem o nome do jogo")
    pv = _num(g.get("preco_venda"))
    dv = str(g.get("data_venda") or "")
    if pv <= 0:
        raise ValueError("preço de venda vazio")
    if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", dv):
        raise ValueError("data da venda inválida")
    pag, val, rec = g.get("pag") or {}, g.get("val") or {}, g.get("rec") or {}
    if not any(pag.get(k) for k in CAMPOS_PAG):
        raise ValueError("forma de pagamento não marcada")
    obs = str(g.get("obs") or "").strip()[:500]
    d = {"nome": nome[:200], "categoria": "games", "data_compra": dv, "preco_compra": _num(g.get("custo")),
         "preco_venda": pv, "data_venda": dv,
         "observacoes": (obs + "\n" if obs else "") + f"Venda lançada pelo painel do catálogo [catalogozera:{venda['id']}]",
         "sub_cats": '["jogo"]', "jogos_desc": nome[:200], "plataforma": "PS4", "status_item": "Vendido",
         "nome_comprador": str(g.get("nome_comprador") or "").strip()[:120],
         "tel_comprador": str(g.get("tel_comprador") or "").strip()[:40],
         "origem_venda": g.get("origem_venda") if g.get("origem_venda") in ORIGENS else "",
         "origem_compra": g.get("origem_compra") if g.get("origem_compra") in ORIGENS else "",
         "fotos": "[]"}
    soma = 0.0
    for k in CAMPOS_PAG:
        d[f"pag_{k}"] = 1 if pag.get(k) else 0
        d[f"val_{k}"] = _num(val.get(k)) if pag.get(k) else 0.0
        soma += d[f"val_{k}"]
    if sum(1 for k in CAMPOS_PAG if pag.get(k)) == 1:  # uma forma só: o valor é o da venda
        for k in CAMPOS_PAG:
            if pag.get(k) and not d[f"val_{k}"]:
                d[f"val_{k}"] = pv
    for k in ("cartao", "pix"):
        r = rec.get(k) or {}
        tipo = r.get("tipo") if pag.get(k) and r.get("tipo") in ("CPF", "CNPJ", "Dinheiro") else ""
        d[f"rec_{k}_tipo"] = tipo
        d[f"rec_{k}_nome"] = str(r.get("nome") or "").strip()[:60] if tipo and tipo != "Dinheiro" else ""
    d["pag_fiado"], d["val_fiado"] = 0, 0.0
    return d


def lancar_na_gestao(venda):
    """Grava a venda como item vendido. Idempotente: procura a marca [catalogozera:id] antes."""
    d = montar_linha(venda)
    marca = f"%[catalogozera:{venda['id']}]%"
    con = sqlite3.connect(GESTAO_DB, timeout=20)
    try:
        with con:
            ja = con.execute("select id from produtos where observacoes like ?", (marca,)).fetchone()
            if ja:
                return ja[0]
            cols = {r[1] for r in con.execute("pragma table_info(produtos)")}
            d = {k: v for k, v in d.items() if k in cols}
            cur = con.execute(f"insert into produtos ({', '.join(d)}) values ({', '.join('?' * len(d))})", list(d.values()))
            return cur.lastrowid
    finally:
        con.close()


def abrir_gestao(motivo):
    """Gravou no banco com a Gestão fechada -> abre a Gestão para enviar ao celular (Gestao/abrir_gestao.py)."""
    def _rodar():
        try:
            import importlib.util
            spec = importlib.util.spec_from_file_location("abrir_gestao", ABRIR_GESTAO)
            m = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(m)
            if m.abrir_se_fechada(motivo):
                print(f"[gestão] Gestão aberta para enviar ao celular ({motivo})")
        except Exception as ex:  # noqa: BLE001
            print(f"[gestão] não consegui abrir a Gestão: {ex}")
    threading.Thread(target=_rodar, daemon=True).start()


def opcoes_gestao():
    """Recebedores mais usados por forma de pagamento (o painel mostra como opções)."""
    rec = {}
    try:
        c = sqlite3.connect(f"file:{GESTAO_DB}?mode=ro", uri=True, timeout=10)
        for k in ("cartao", "pix"):
            rec[k] = [{"tipo": t, "nome": n} for t, n, _ in c.execute(
                f"select rec_{k}_tipo, trim(rec_{k}_nome), count(*) from produtos where pag_{k}=1 and coalesce(rec_{k}_tipo,'')!='' "
                f"group by 1, 2 order by 3 desc limit 6")]
        c.close()
    except sqlite3.Error as exc:
        print(f"[gestão] opções: {exc}")
    return {"origens": ORIGENS, "recebedores": rec}


# --------------------------------------------------------------------------- anúncios parecidos
_ROMANOS = {"ii": "2", "iii": "3", "iv": "4", "v": "5", "vi": "6"}
_RUIDO = {"ps4", "ps5", "playstation", "olx", "pay", "faco", "faço", "midia", "fisica", "jogo", "original", "aceito",
          "cartao", "de", "do", "da", "the", "edition", "edicao", "e", "o", "a", "para", "com", "seu", "usado", "game",
          "marvel", "marvels", "s", "remasterizado", "remastered", "complete", "completa", "goty", "hits"}


def _tokens(txt):
    t = unicodedata.normalize("NFD", str(txt or "")).encode("ascii", "ignore").decode().lower()
    t = re.sub(r"\(.*?\)", " ", t)
    t = t.split(" - ")[0] if " - " in t else t   # "GTA V PS4 - Olx Pay" -> "GTA V PS4"
    t = t.replace("spider-man", "spiderman").replace("spider man", "spiderman").replace("part ", "")
    t = re.sub(r"[^a-z0-9]+", " ", t)
    out = []
    for p in t.split():
        p = _ROMANOS.get(p, p)
        if p not in _RUIDO:
            out.append(p)
    return out


def parecido(nome_jogo, titulo):
    a, b = set(_tokens(nome_jogo)), set(_tokens(titulo))
    if not a or not b:
        return 0.0
    # os números precisam ser os mesmos dos dois lados (FIFA 18 ≠ FIFA 19; The Last of Us ≠ The Last of Us 2)
    if {x for x in a if x.isdigit()} != {x for x in b if x.isdigit()}:
        return 0.0
    igual = lambda x, y: x == y or (min(len(x), len(y)) >= 5 and (x.startswith(y) or y.startswith(x)))  # noqa: E731
    comum_a = sum(1 for x in a if any(igual(x, y) for y in b))
    comum_b = sum(1 for y in b if any(igual(x, y) for x in a))
    # metade: quanto do nome do jogo está no título; metade: quanto do título é o nome do jogo
    return round(comum_a / len(a) * 0.5 + comum_b / len(b) * 0.5, 3)


def palavras_busca(nomes):
    """Palavras para a busca "Pesquisar seus classificados" do Facebook (procura por palavra, em qualquer
    ordem): o nome sem acento e sem o que vem entre parênteses, e cada palavra útil sozinha."""
    buscas = []
    for nome in nomes:
        t = unicodedata.normalize("NFD", str(nome or "")).encode("ascii", "ignore").decode().lower()
        t = re.sub(r"\(.*?\)", " ", t)
        palavras = [p for p in re.split(r"[^a-z0-9]+", t)
                    if p and p not in _RUIDO and (len(p) >= 3 or any(ch.isdigit() for ch in p))]
        for q in [" ".join(palavras)] + palavras:
            if q and q not in buscas:
                buscas.append(q)
    return buscas[:25]


def candidatos(nome_jogo, lista):
    res = []
    for an in lista or []:
        if an.get("vendido"):
            continue
        s = parecido(nome_jogo, an.get("titulo"))
        if s >= 0.5:
            res.append({**an, "score": s})
    res.sort(key=lambda x: -x["score"])
    return res[:6]


# --------------------------------------------------------------------------- abrir o perfil do Chrome
def perfil_da_extensao():
    """Pasta do perfil do Chrome onde a extensão (pasta extensao/) está instalada (ex.: "Profile 4")."""
    ud = os.path.expandvars(r"%LOCALAPPDATA%\Google\Chrome\User Data")
    alvo = os.path.normcase(os.path.abspath(PASTA_EXTENSAO))
    try:
        perfis = [n for n in os.listdir(ud) if n == "Default" or n.startswith("Profile ")]
    except OSError:
        return ""
    for n in perfis:
        for arq in ("Secure Preferences", "Preferences"):
            d = _ler(os.path.join(ud, n, arq), {})
            for ext in ((d.get("extensions") or {}).get("settings") or {}).values():
                caminho = str(ext.get("path") or "")
                if caminho and os.path.normcase(os.path.abspath(caminho)) == alvo:
                    return n
    return ""


def tem_trabalho():
    est = ler_estado()
    if est.get("precisaListar"):
        return True
    return any((s.get("mkt") or {}).get("estado") == "removendo" for s in est["vendas"].values())


def acordar_perfil():
    """Há trabalho para a extensão e ela não dá sinal há 2,5 min (Chrome fechado ou sem esse perfil aberto):
    abre o perfil dela. 1ª vez sem janela (--no-startup-window); se ela continuar quieta, abre uma janela
    com /acordar (a extensão fecha essa janela assim que acorda). No máximo 4 tentativas seguidas."""
    a = _mem["acordar"]
    if time.time() - _mem.get("inicio", 0) < 150:   # recém-ligado: dá tempo de a extensão dar sinal
        return
    if time.time() - _mem["ping"] < 150:
        a["n"] = 0
        return
    # a extensão pegou uma tarefa há pouco: está trabalhando (não pergunta nada enquanto isso), não está dormindo
    ex = _mem["exec"]
    if time.time() - max(_mem["listar_pedido"], ex["em"] if ex else 0) < 5 * 60:
        return
    if not tem_trabalho() or not CHROME_EXE or a["n"] >= 4:
        return
    if a["n"] and time.time() - a["ultimo"] < (3 * 60 if a["n"] == 1 else 15 * 60):
        return
    perfil = perfil_da_extensao()
    if not perfil:
        print(f"[chrome] {time.strftime('%H:%M')} há trabalho, mas não achei o perfil com a extensão instalada")
        a["n"] = 4
        return
    com_janela = a["n"] >= 1
    a["n"] += 1
    a["ultimo"] = time.time()
    args = [CHROME_EXE, f"--profile-directory={perfil}"] + (
        ["--new-window", f"http://localhost:{PORT}/acordar"] if com_janela else ["--no-startup-window"])
    try:
        subprocess.Popen(args, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, close_fds=True,
                         creationflags=getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0))
        print(f"[chrome] {time.strftime('%H:%M')} abri o perfil '{perfil}' "
              + ("numa janela (sem janela não acordou)" if com_janela else "em segundo plano"))
    except OSError as exc:
        print(f"[chrome] não consegui abrir o perfil: {exc}")


# --------------------------------------------------------------------------- laço principal
def processar():
    vendas, _ = ler_gist()
    if vendas is None:
        return
    agora = time.time()
    limite = (agora - DIAS_VENDAS * 86400) * 1000
    abriu = False
    with _lock:
        est = ler_estado()
        an = est["anuncios"]
        precisa_listar = False
        for v in vendas:
            if (v.get("ts") or 0) < limite:
                continue
            s = est["vendas"].setdefault(v["id"], {"nome": (v.get("jogo") or {}).get("nome", "")})
            # 1) Gestão
            g = s.get("gestao") or {}
            if not g.get("ok") and g.get("tentou") != (v.get("gestao") or {}).get("ts", v.get("ts")):
                try:
                    pid = lancar_na_gestao(v)
                    s["gestao"] = {"ok": True, "id": pid, "em": int(agora * 1000)}
                    print(f"[gestão] venda lançada: {s['nome']} (id {pid})")
                    abriu = True
                except (ValueError, sqlite3.Error, OSError) as exc:
                    s["gestao"] = {"ok": False, "erro": str(exc)[:200], "tentou": (v.get("gestao") or {}).get("ts", v.get("ts")),
                                   "em": int(agora * 1000)}
                    print(f"[gestão] {s['nome']}: {exc}")
            # 2) anúncios (só quando era a última unidade)
            if not v.get("ultima"):
                s["mkt"] = {"estado": "nao"}
                continue
            m = s.setdefault("mkt", {"estado": "procurando"})
            pula_olx = (v.get("gestao") or {}).get("origem_venda") == "OlxPay"
            m["pulaOlx"] = pula_olx
            if v.get("naoRemover"):
                if m["estado"] in ("procurando", "escolher"):
                    m["estado"] = "cancelado"
                continue
            if m["estado"] == "procurando":
                if (an.get("em") or 0) > (v.get("ts") or 0) / 1000:
                    nome = s["nome"]
                    m["fb"] = {"candidatos": candidatos(nome, an.get("fb"))}
                    m["olx"] = {"candidatos": [] if pula_olx else candidatos(nome, an.get("olx"))}
                    m["estado"] = "escolher"
                else:
                    precisa_listar = True
            elif m["estado"] == "escolher":
                c = v.get("confirmar") or {}
                if c.get("ts") and c.get("ts") != m.get("confirmouTs"):
                    fila = []
                    for plat in ("fb", "olx"):
                        if plat == "olx" and pula_olx:
                            continue
                        lista = {a["id"]: a for a in (an.get(plat) or [])}
                        for a in (m.get(plat) or {}).get("candidatos", []):
                            lista.setdefault(a["id"], a)
                        for aid in c.get(plat) or []:
                            if aid in lista:
                                fila.append({"plat": plat, "id": aid, "titulo": lista[aid].get("titulo"),
                                             "url": lista[aid].get("url"), "ok": None})
                    m["confirmouTs"] = c["ts"]
                    m["fila"] = fila
                    m["estado"] = "removendo" if fila else "feito"
                    if fila:
                        print(f"[anúncios] {s['nome']}: confirmado remover {len(fila)} anúncio(s)")
                elif v.get("buscar") and v.get("buscar") != m.get("buscouTs"):
                    m["buscouTs"] = v["buscar"]
                    m["estado"] = "procurando"
                    an["em"] = 0
                    precisa_listar = True
            if m["estado"] == "removendo" and all(x.get("ok") is not None for x in m.get("fila", [])):
                m["estado"] = "feito"
        # listas velhas também são renovadas quando há alguém escolhendo (para o "Buscar de novo")
        est["precisaListar"] = precisa_listar
        _gravar(ESTADO, est)
    if abriu:
        abrir_gestao("Catalogozera: venda do painel")
    publicar_status()


def publicar_status():
    with _lock:
        est = ler_estado()
        an = est["anuncios"]
        status = {
            "vendas": {k: v for k, v in est["vendas"].items()},
            "anuncios": {"fb": an.get("fb") or [], "olx": an.get("olx") or [], "em": an.get("em") or 0,
                         "erros": an.get("erros") or {}},
            "opcoes": opcoes_gestao(),
            "servidor": {"em": int(time.time() * 1000), "extensao": int(_mem["ping"] * 1000)},
        }
    try:
        gravar_status(status)
        _mem["erro_gist"] = ""
    except Exception as exc:  # noqa: BLE001
        _mem["erro_gist"] = str(exc)
        print(f"[gist] status: {exc}")


def laco():
    while True:
        try:
            processar()
            _mem["erro_gist"] = ""
        except Exception as exc:  # noqa: BLE001
            _mem["erro_gist"] = str(exc)
            print(f"[laço] {time.strftime('%H:%M:%S')} {exc}")
        try:
            acordar_perfil()
        except Exception as exc:  # noqa: BLE001
            print(f"[chrome] {exc}")
        # sem nada em andamento, lê o Gist a cada 1 min (economiza a cota da API, dividida com os outros apps);
        # o painel aberto no PC acorda o laço na hora quando grava uma venda
        est = ler_estado()
        andando = any((s.get("mkt") or {}).get("estado") in ("procurando", "escolher", "removendo") for s in est["vendas"].values())
        _acordar.wait(max(LER_S if andando else 60, _mem.get("limite_ate", 0) - time.time()))
        _acordar.clear()


# --------------------------------------------------------------------------- cópia do PC em dia com o GitHub
# O painel grava o catálogo direto no GitHub; esta pasta é só uma cópia. A cada 5 min puxa o que mudou
# (só avanço simples: se houver alteração local não publicada, não mexe e avisa no log).
GIT_S = 5 * 60
_SEM_JANELA = getattr(subprocess, "CREATE_NO_WINDOW", 0)


def _git(*args, timeout=60):
    r = subprocess.run(["git", "-c", "safe.directory=" + BASE_DIR.replace("\\", "/"), *args], cwd=BASE_DIR,
                       capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=timeout,
                       creationflags=_SEM_JANELA)
    return r.returncode, (r.stdout + r.stderr).strip()


def atualizar_copia():
    cod, out = _git("fetch", "-q", "origin")
    if cod:
        return print(f"[git] fetch falhou: {out[:200]}")
    cod, cont = _git("rev-list", "--left-right", "--count", "HEAD...@{u}")
    if cod:
        return print(f"[git] {cont[:200]}")
    frente, atras = (int(x) for x in cont.split())
    if not atras:
        return
    _, sujo = _git("status", "--porcelain", "--untracked-files=no")
    if sujo or frente:
        return print(f"[git] {atras} alteração(ões) no GitHub, mas a cópia do PC tem mudanças não publicadas: não atualizei")
    cod, out = _git("pull", "-q", "--ff-only")
    print(f"[git] {time.strftime('%H:%M:%S')} " + (f"cópia atualizada ({atras} alteração(ões) do painel)" if not cod else f"pull falhou: {out[:200]}"))


def laco_git():
    while True:
        try:
            atualizar_copia()
        except Exception as exc:  # noqa: BLE001
            print(f"[git] {exc}")
        time.sleep(GIT_S)


# --------------------------------------------------------------------------- API da extensão
def proxima_tarefa():
    agora = time.time()
    with _lock:
        est = ler_estado()
        # 1) remover anúncios confirmados (um por vez)
        ex = _mem["exec"]
        if ex and agora - ex["em"] < EXEC_TIMEOUT_S:
            return None
        for vid, s in est["vendas"].items():
            m = s.get("mkt") or {}
            if m.get("estado") != "removendo":
                continue
            for i, item in enumerate(m.get("fila") or []):
                if item.get("ok") is None:
                    _mem["exec"] = {"em": agora, "venda": vid, "i": i}
                    return {"tipo": "executar", "venda": vid, "i": i, "plat": item["plat"], "anuncio": item}
        # 2) listar os anúncios (no Facebook, pela busca da página com as palavras dos jogos)
        if est.get("precisaListar") and agora - _mem["listar_pedido"] > LISTAR_TIMEOUT_S:
            _mem["listar_pedido"] = agora
            nomes = [s.get("nome") or "" for s in est["vendas"].values() if (s.get("mkt") or {}).get("estado") == "procurando"]
            return {"tipo": "listar", "buscas": palavras_busca(nomes)}
    return None


def receber_anuncios(corpo):
    with _lock:
        est = ler_estado()
        an = est["anuncios"]
        for plat in ("fb", "olx"):
            if isinstance(corpo.get(plat), list):
                an[plat] = [{"id": str(a.get("id") or "")[:80], "titulo": str(a.get("titulo") or "")[:200],
                             "preco": str(a.get("preco") or "")[:30], "url": str(a.get("url") or "")[:300],
                             "vendido": bool(a.get("vendido"))} for a in corpo[plat] if a.get("id")]
        an["erros"] = {k: str(corpo.get(k))[:200] for k in ("erroFb", "erroOlx") if corpo.get(k)}
        an["em"] = time.time()
        _gravar(ESTADO, est)
        _mem["listar_pedido"] = 0
    print(f"[anúncios] lista recebida: {len(an.get('fb') or [])} no Facebook, {len(an.get('olx') or [])} na OLX"
          + (f" (erros: {an['erros']})" if an["erros"] else ""))
    _acordar.set()


def receber_resultado(corpo):
    with _lock:
        est = ler_estado()
        s = est["vendas"].get(str(corpo.get("venda")))
        try:
            item = s["mkt"]["fila"][int(corpo.get("i"))]
        except (TypeError, KeyError, IndexError, ValueError):
            return False
        item["ok"] = bool(corpo.get("ok"))
        item["erro"] = str(corpo.get("erro") or "")[:200]
        item["em"] = int(time.time() * 1000)
        if all(x.get("ok") is not None for x in s["mkt"]["fila"]):
            s["mkt"]["estado"] = "feito"
        _gravar(ESTADO, est)
        _mem["exec"] = None
    print(f"[anúncios] {item['plat']} {item.get('titulo')!r}: {'ok' if item['ok'] else 'ERRO ' + item['erro']}")
    _acordar.set()
    return True


# --------------------------------------------------------------------------- HTTP
PAGINA = """<!doctype html><html lang="pt-BR"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Catalogozera (servidor)</title>
<style>body{font:15px system-ui,sans-serif;background:#0b0d1f;color:#eef0ff;max-width:640px;margin:0 auto;padding:24px 16px}
h1{font-size:20px}.box{background:#161a38;border:1px solid #262b55;border-radius:12px;padding:16px;margin:12px 0}
input{width:100%;box-sizing:border-box;padding:10px;border-radius:8px;border:1px solid #262b55;background:#0b0d1f;color:#eef0ff;font:inherit}
button{margin-top:10px;padding:10px 16px;border:0;border-radius:8px;font-weight:700;background:linear-gradient(90deg,#2f8cff,#9b4dff);color:#fff;cursor:pointer}
a{color:#33d6ff}.ok{color:#25d366}.erro{color:#ff6b8a}small{color:#9aa0c8}</style>
<h1>Catalogozera — servidor do PC</h1>
<div class="box" id="st">Carregando…</div>
<div class="box"><b>Token do GitHub</b><p><small>O mesmo token do painel do catálogo, com as permissões <b>public_repo</b> e <b>gist</b>.</small></p>
<input id="tk" type="password" placeholder="ghp_..."><button id="ok">Conectar</button><p id="msg"></p></div>
<script>
async function st(){ const r=await (await fetch('/api/estado')).json(); document.getElementById('st').innerHTML=
 `<div>Gist: ${r.gist?'<span class=ok>conectado</span>':'<span class=erro>não conectado</span>'} ${r.erroGist?'<br><span class=erro>'+r.erroGist+'</span>':''}</div>
  <div>Extensão do Chrome: ${r.extensao?'<span class=ok>ativa ('+r.extensao+')</span>':'<span class=erro>sem contato</span> — carregue a pasta extensao no perfil João'}</div>
  <div>Vendas lançadas na Gestão: <b>${r.lancadas}</b></div><div><a href="${r.painel}" target=_blank>Abrir o painel</a></div>`; }
document.getElementById('ok').onclick=async()=>{ const m=document.getElementById('msg'); m.textContent='Conectando…';
 const r=await (await fetch('/api/config',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({token:document.getElementById('tk').value})})).json();
 m.innerHTML=r.ok?'<span class=ok>Conectado.</span>':'<span class=erro>'+r.erro+'</span>'; st(); };
st(); setInterval(st,10000);
</script></html>"""


class Handler(BaseHTTPRequestHandler):
    def log_message(self, fmt, *args):
        pass

    def _cors(self):
        origem = self.headers.get("Origin") or ""
        if origem.startswith("chrome-extension://") or origem in ("https://drakezera1337.github.io",
                                                                   f"http://localhost:{PORT}", f"http://127.0.0.1:{PORT}"):
            self.send_header("Access-Control-Allow-Origin", origem)
            self.send_header("Access-Control-Allow-Headers", "Content-Type")
            self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
            self.send_header("Access-Control-Allow-Private-Network", "true")

    def _origem_ok(self):
        origem = self.headers.get("Origin")
        return (origem is None or origem in ("https://drakezera1337.github.io", f"http://localhost:{PORT}",
                                             f"http://127.0.0.1:{PORT}") or origem.startswith("chrome-extension://"))

    def _json(self, obj, status=200):
        data = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self._cors()
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def _body(self):
        n = int(self.headers.get("Content-Length") or 0)
        if not n or n > 2_000_000:
            return {}
        try:
            return json.loads(self.rfile.read(n).decode("utf-8"))
        except (ValueError, UnicodeDecodeError):
            return {}

    def do_OPTIONS(self):
        self.send_response(204)
        self._cors()
        self.end_headers()

    def do_GET(self):
        path = urllib.parse.urlparse(self.path).path
        if path == "/":
            data = PAGINA.encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)
            return
        if path == "/acordar":  # janela aberta pelo servidor para o perfil da extensão carregar
            data = ("<!doctype html><meta charset=utf-8><title>Catalogozera</title><body style='font:16px sans-serif;"
                    "padding:40px;background:#0b0d1f;color:#eef0ff'><h2>Catalogozera: conferindo seus anúncios</h2>"
                    "<p>Esta janela foi aberta para a extensão fazer o trabalho das vendas do painel. Ela fecha sozinha;"
                    " se não fechar, pode fechar.</p>").encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)
            return
        if path == "/api/estado":
            est = ler_estado()
            cfg = ler_cfg()
            ping = _mem["ping"]
            return self._json({"gist": bool(cfg.get("gistId")), "erroGist": _mem["erro_gist"],
                               "extensao": time.strftime("%H:%M", time.localtime(ping)) if time.time() - ping < 180 else "",
                               "lancadas": sum(1 for s in est["vendas"].values() if (s.get("gestao") or {}).get("ok")),
                               "painel": SITE_PAINEL})
        if path == "/api/tarefa":  # a extensão pergunta a cada minuto
            if not self._origem_ok():
                return self._json({"erro": "origem"}, 403)
            _mem["ping"] = time.time()
            return self._json({"tarefa": proxima_tarefa()})
        self._json({"erro": "não encontrado"}, 404)

    def do_POST(self):
        path = urllib.parse.urlparse(self.path).path
        if not self._origem_ok():
            return self._json({"erro": "origem"}, 403)
        corpo = self._body()
        if path == "/api/config":
            try:
                return self._json({"ok": True, "gistId": conectar(corpo.get("token"))})
            except Exception as exc:  # noqa: BLE001
                return self._json({"ok": False, "erro": str(exc)})
        if path == "/api/anuncios":
            receber_anuncios(corpo)
            return self._json({"ok": True})
        if path == "/api/resultado":
            return self._json({"ok": receber_resultado(corpo)})
        if path == "/api/agora":  # o painel avisa que gravou uma venda: lê o Gist já
            _acordar.set()
            return self._json({"ok": True})
        self._json({"erro": "não encontrado"}, 404)


class Servidor(ThreadingHTTPServer):
    allow_reuse_address = False   # no Windows, reusar a porta deixaria abrir duas instâncias
    daemon_threads = True

    def handle_error(self, request, client_address):
        if isinstance(sys.exc_info()[1], (ConnectionResetError, ConnectionAbortedError, BrokenPipeError)):
            return
        super().handle_error(request, client_address)


def log_sem_janela():
    """Com pythonw.exe não há console: as mensagens vão para server.log (máx. ~1 MB + o anterior)."""
    if sys.stdout is not None:
        return
    caminho = os.path.join(BASE_DIR, "server.log")
    if os.path.exists(caminho) and os.path.getsize(caminho) > 1_000_000:
        os.replace(caminho, caminho + ".1")
    arquivo = open(caminho, "a", encoding="utf-8", buffering=1)
    sys.stdout = sys.stderr = arquivo


def main():
    log_sem_janela()
    try:
        server = Servidor(("127.0.0.1", PORT), Handler)
    except OSError:
        print(f"O Catalogozera já está rodando (porta {PORT} ocupada).")
        return
    _mem["inicio"] = time.time()
    print(f"\n--- iniciado em {time.strftime('%d/%m/%Y %H:%M:%S')} ---")
    threading.Thread(target=laco, daemon=True).start()
    threading.Thread(target=laco_git, daemon=True).start()
    cfg = ler_cfg()
    print("=" * 60)
    print(" CATALOGOZERA (servidor) rodando!")
    print(f"   No PC:   http://localhost:{PORT}/")
    print(f"   Gist:    {'conectado' if cfg.get('gistId') else 'cole o token em http://localhost:%d/' % PORT}")
    print("=" * 60)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()

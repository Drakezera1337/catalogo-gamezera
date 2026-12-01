# Catalogozera 🎮

Catálogo de jogos PS4 da Gamezera para os clientes (`index.html`) e painel de edição (`admin.html`),
publicados no GitHub Pages: https://drakezera1337.github.io/catalogo-gamezera/

## Aba "PS4 desbloqueado"

Jogos baixados para instalar no PS4 desbloqueado do cliente: `desbloqueados.json` (id, nome, `plat` PS4/PS2/PS1,
`gb` = jogo + atualizações/DLCs, `cod` = CUSA/SLUS do pacote) e capas em `capas-desb/`.
Link direto para o cliente: https://drakezera1337.github.io/catalogo-gamezera/#desbloqueados
No painel, aba **🔓 PS4 desbloqueado**: editar, arrastar, trocar capa, gerar foto (sem preços, etiqueta da plataforma)
e **Importar lista (CSV)** dos HDs, que acrescenta só os jogos novos (reconhece pelo `cod`).

## Vendas pelo painel → Gestão e anúncios

```
Painel (💰 Vendeu) ──┬─ jogos.json (desconta 1 unidade; zerou → Vendido)
                     └─ vendas.json no Gist secreto "Catalogozera – vendas"
                              │
server.py (PC, :8796) ── lê a cada 30 s ──> lança a venda na Gestão (gestao_vendas.db)
        │                                   e abre a Gestão se estiver fechada (envia ao celular)
        │ última unidade?
        └─> extensão do Chrome (perfil João) lista os anúncios do Facebook e da OLX
            → status.json no Gist → painel (🧾 Vendas) mostra os parecidos → você CONFIRMA
            → Facebook: "Marcar como vendido" · OLX: "Excluir" (pula a OLX se a venda foi pelo OLX Pay)
```

- **Token do painel**: classic, com `public_repo` e `gist`
  ([criar](https://github.com/settings/tokens/new?scopes=public_repo,gist&description=Catalogozera%20(painel%20e%20vendas)),
  validade "No expiration"). Aberto no PC, o painel passa o token para o servidor sozinho; ou cole em http://localhost:8796/.
- **Servidor**: `server.py`, sem janela (`pythonw`, atalho **Catalogozera (servidor)** na pasta Inicializar);
  mensagens em `server.log`. `iniciar.bat` roda com janela; `parar.bat` para. Fora do git: `servidor.json`, `estado.json`.
- **Extensão**: pasta `extensao/`, carregada sem compactação **só no perfil João** do Chrome (onde Facebook e OLX
  estão logados). Pergunta ao servidor a cada minuto; abre as páginas numa janela pequena e fecha no fim.
- Nada é removido dos sites sem a confirmação no painel. Venda na Gestão nunca é desfeita automaticamente.

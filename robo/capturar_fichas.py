"""Completa a ficha dos processos no JurídicoSmart com o que só aparece logado:
valor da causa, partes, capa (classe, órgão, assuntos, autuação) e andamento
(eproc TJRS 1º/2º grau e PJe TRT4).

O site informa quais processos ainda estão sem valor da causa (/api/robo/pendentes);
o robô abre cada um no sistema certo e devolve os dados (/api/robo/complemento).

Uso:
  py capturar_fichas.py
Na primeira vez o robô pede autorização ao site (pareamento, sem senha): basta aprovar o código
em https://juridicosmart.onrender.com/parear estando logado.
"""
import re
import sys

import keyring
import requests
from playwright.sync_api import sync_playwright

import config
from login import abrir_sessao_assistida, avisar, esperar

SERVIDOR = "https://juridicosmart.onrender.com"


def _hdr(tok):
    return {"X-Robo-Token": tok}


def parear():
    """Pede acesso ao site; a autorização é dada no JurídicoSmart (logado), sem senha."""
    import socket, time
    r = requests.post(f"{SERVIDOR}/api/robo/parear", json={"dispositivo": socket.gethostname()}, timeout=120)
    r.raise_for_status()
    d = r.json()
    keyring.set_password(config.SERVICO_KEYRING, "juridicosmart:token", d["token"])
    print(f"Pedido de autorização enviado. Código: {d['codigo']}")
    print(f"Aprovar em: {d['aprovar_em']}")
    try:
        avisar(f"JurídicoSmart: autorize o robô (código {d['codigo']}) em {d['aprovar_em']}")
    except Exception:
        pass
    for _ in range(180):  # até 15 minutos
        time.sleep(5)
        if requests.get(f"{SERVIDOR}/api/robo/status", headers=_hdr(d["token"]), timeout=60).json().get("aprovado"):
            print("Robô autorizado.")
            return d["token"]
    sys.exit("Autorização não recebida em 15 minutos. Rode de novo.")


def token():
    tok = keyring.get_password(config.SERVICO_KEYRING, "juridicosmart:token")
    if tok:
        try:
            if requests.get(f"{SERVIDOR}/api/robo/status", headers=_hdr(tok), timeout=120).json().get("aprovado"):
                return tok
        except Exception as e:
            sys.exit(f"Não consegui falar com o JurídicoSmart: {e}")
    return parear()


def valor_br(txt):
    m = re.search(r"R\$\s*([\d.]+,\d{2})", txt or "")
    return float(m.group(1).replace(".", "").replace(",", ".")) if m else None


def fmt_cnj(n):
    return f"{n[:7]}-{n[7:9]}.{n[9:13]}.{n[13]}.{n[14:16]}.{n[16:]}"


# ------------------------------------------------------------------ eproc
def ficha_eproc(page, numero):
    from baixar_eproc import abrir_processo
    abrir_processo(page, numero)
    if not page.locator("#tblPartesERepresentantes").count():
        raise RuntimeError("processo não abriu (sem acesso? sigilo?)")
    partes = page.evaluate("""() => {
        const t = document.querySelector('#tblPartesERepresentantes');
        const cab = [...t.querySelectorAll('th')].map(th => th.innerText.trim());
        const cols = cab.map(() => []);
        t.querySelectorAll('tr').forEach(tr => [...tr.querySelectorAll('td')].forEach((td, i) => {
            td.querySelectorAll('.infraNomeParte').forEach(e => { const n = e.innerText.trim(); if (n && cols[i]) cols[i].push(n); });
        }));
        return cab.map((c, i) => ({papel: c, nomes: [...new Set(cols[i])]}));
    }""")
    dados = {"fonte": "eproc TJRS (capa)", "sistema": "eproc"}
    capa = page.evaluate("""() => {
        const t = id => (document.getElementById(id) || {innerText: ''}).innerText.trim();
        const assuntos = [...document.querySelectorAll('#fldAssuntos tr')].map(tr => {
            const c = [...tr.querySelectorAll('td')].map(td => td.innerText.trim()); return c[1] || c[0] || '';
        }).filter(Boolean);
        const eventos = [...document.querySelectorAll('#tblEventos tr')].map(tr => {
            const c = [...tr.querySelectorAll('td')].map(td => td.innerText.trim().replace(/\\s+/g, ' '));
            return c.length >= 3 ? {num: c[0], data: c[1], desc: c[2]} : null;
        }).filter(e => e && /^\\d+$/.test(e.num));
        return {classe: t('txtClasse'), autuacao: t('txtAutuacao'), situacao: t('txtSituacao'),
                orgao: t('txtOrgaoJulgador'), juiz: t('txtMagistrado'), assuntos, eventos};
    }""")
    def iso(br):
        m = re.match(r"(\d{2})/(\d{2})/(\d{4})(?:\s+(\d{2}:\d{2}:\d{2}))?", br or "")
        return f"{m.group(3)}-{m.group(2)}-{m.group(1)}" + (f"T{m.group(4)}" if m.group(4) else "") if m else None
    grau = "2º grau" if numero.endswith("7000") else "1º grau"
    dados.update({"classe": capa["classe"].title() or None, "orgao": capa["orgao"] or None, "grau": grau,
                  "assuntos": ", ".join(capa["assuntos"]) or None,
                  "data_ajuizamento": (iso(capa["autuacao"]) or "")[:10] or None})
    movs = [{"grau": grau, "data_hora": iso(e["data"]), "codigo": int(e["num"]), "nome": e["desc"][:500]}
            for e in capa["eventos"] if iso(e["data"])]
    if movs:
        movs.sort(key=lambda m: m["data_hora"], reverse=True)
        dados["movimentos"] = movs
        dados["ultima_movimentacao"], dados["ultima_movimentacao_data"] = movs[0]["nome"], movs[0]["data_hora"]
    for i, col in enumerate(partes[:2]):
        if col["nomes"]:
            papel = col["papel"].title()
            dados["polo_ativo" if i == 0 else "polo_passivo"] = "; ".join(f"{n} ({papel})" for n in col["nomes"])
    # "Informações Adicionais" é carregado sob demanda e traz o valor da causa
    leg = page.locator("#legInfAdicional")
    if leg.count():
        leg.first.click()
        try:
            page.wait_for_function(
                "() => (document.querySelector('#fldInformacoesAdicionais_content')||{innerText:''}).innerText.length > 20",
                timeout=20000)
        except Exception:
            pass
        info = page.inner_text("#fldInformacoesAdicionais_content") if page.locator(
            "#fldInformacoesAdicionais_content").count() else ""
        m = re.search(r"Valor da Causa[^\n]*?\n?\s*(R\$\s*[\d.]+,\d{2})", info, re.I)
        dados["valor_causa"] = valor_br(m.group(1)) if m else None
    return dados


# ------------------------------------------------------------------ PJe TRT4
def abrir_pje(pw):
    from pje_login_auto import ARGS_PJE
    ctx = pw.chromium.launch_persistent_context(user_data_dir=str(config.PERFIS / "pje"), headless=False,
                                                args=ARGS_PJE, locale="pt-BR",
                                                viewport={"width": 1366, "height": 900})
    page = ctx.pages[0] if ctx.pages else ctx.new_page()
    page.goto("https://pje.trt4.jus.br/pjekz/painel/usuario-externo", wait_until="domcontentloaded", timeout=60000)
    page.wait_for_timeout(5000)
    logado = lambda: "/pjekz/" in page.url and "login" not in page.url.lower() and "sso." not in page.url
    if not logado():
        try:
            from pje_login_auto import login_certificado
            login_certificado(page, minutos=3, grau=1)
        except Exception as e:
            print(f"[pje] login automático falhou: {str(e)[:150]}")
    if not logado():
        avisar("JurídicoSmart: entre no PJe com o cartão da OAB na janela que abriu. O robô espera 10 min.")
        if not esperar(logado, 10):
            ctx.close()
            return None, None
    page.wait_for_timeout(5000)
    return ctx, page


def ficha_pje(page, numero):
    from pje_api import _get
    base = "https://pje.trt4.jus.br"
    achados = _get(page, f"{base}/pje-comum-api/api/pessoas/fisicas/advogados/numeroprocessos?numeroProcesso={fmt_cnj(numero)}")
    if not achados:
        raise RuntimeError("processo não encontrado no acervo do advogado")
    pid = achados[0]["idProcesso"]
    p = _get(page, f"{base}/pje-comum-api/api/processos/id/{pid}")
    dados = {"fonte": "PJe TRT4 (dados do processo)", "valor_causa": p.get("valorDaCausa"), "sistema": "PJe",
             "grau": f"{p.get('instancia', 1)}º grau",
             "classe": (p.get("classeJudicial") or {}).get("descricao"),
             "data_ajuizamento": (p.get("autuadoEm") or p.get("distribuidoEm") or "")[:10] or None,
             "orgao": (p.get("orgaoJulgador") or {}).get("descricao")}
    try:  # andamento (nome do endpoint varia entre versões do PJe; se falhar, segue sem)
        movs = _get(page, f"{base}/pje-comum-api/api/processos/id/{pid}/movimentos?pagina=1&tamanhoPagina=200")
        lista = movs.get("resultado", movs) if isinstance(movs, dict) else movs
        mv = [{"grau": dados["grau"], "data_hora": (m.get("dataAtualizacao") or m.get("data") or "")[:19],
               "codigo": m.get("id"), "nome": (m.get("titulo") or m.get("descricao") or m.get("movimento") or "")[:500]}
              for m in (lista or []) if isinstance(m, dict)]
        mv = [m for m in mv if m["data_hora"] and m["nome"]]
        if mv:
            mv.sort(key=lambda m: m["data_hora"], reverse=True)
            dados["movimentos"] = mv
            dados["ultima_movimentacao"], dados["ultima_movimentacao_data"] = mv[0]["nome"], mv[0]["data_hora"]
    except Exception as e:
        print(f"   andamento não lido: {str(e)[:100]}")
    try:
        partes = _get(page, f"{base}/pje-comum-api/api/processos/id/{pid}/partes")
        for polo, chave in (("ATIVO", "polo_ativo"), ("PASSIVO", "polo_passivo")):
            lista = partes.get(polo) if isinstance(partes, dict) else None
            if lista:
                dados[chave] = "; ".join(
                    f"{x.get('nome')} ({(x.get('tipo') or polo.title()).title()})" for x in lista if x.get("nome"))
    except Exception as e:
        print(f"   partes não lidas: {str(e)[:100]}")
    return dados


# ------------------------------------------------------------------ principal
def main():
    tok = token()
    r = requests.get(f"{SERVIDOR}/api/robo/pendentes", headers=_hdr(tok), timeout=120)
    if r.status_code == 401:
        keyring.delete_password(config.SERVICO_KEYRING, "juridicosmart:token")
        tok = parear()
        r = requests.get(f"{SERVIDOR}/api/robo/pendentes", headers=_hdr(tok), timeout=120)
    if not r.ok:
        sys.exit(f"O site respondeu {r.status_code}: {r.text[:200]}")
    pend = r.json()
    print(f"{len(pend)} processo(s) para completar/atualizar.")
    eproc1 = [p["numero"] for p in pend if p["numero"][13:16] == "821" and not p["numero"].endswith("7000")]
    eproc2 = [p["numero"] for p in pend if p["numero"][13:16] == "821" and p["numero"].endswith("7000")]
    pje = [p["numero"] for p in pend if p["numero"][13:16] == "504"]
    outros = [p["numero"] for p in pend if p["numero"] not in eproc1 + eproc2 + pje]
    if outros:
        print("Sem robô para estes tribunais ainda:", ", ".join(fmt_cnj(n) for n in outros))
    ok, falhas = 0, []

    def enviar(n, dados):
        nonlocal ok
        r = requests.post(f"{SERVIDOR}/api/robo/complemento", json={"numero": n, **dados}, headers=_hdr(tok), timeout=90)
        print(f"  {fmt_cnj(n)}: valor {dados.get('valor_causa')} -> {r.status_code} {r.json().get('atualizados', '')}")
        ok += r.ok

    with sync_playwright() as pw:
        for sistema, lista in (("eproc", eproc1), ("eproc2g", eproc2)):
            if not lista:
                continue
            ctx, page, status = abrir_sessao_assistida(pw, sistema)
            print(f"[{sistema}] {status}")
            for n in lista:
                try:
                    enviar(n, ficha_eproc(page, n))
                except Exception as e:
                    falhas.append(f"{fmt_cnj(n)} ({str(e)[:80]})")
            ctx.close()
        if pje:
            ctx, page = abrir_pje(pw)
            if not page:
                falhas += [f"{fmt_cnj(n)} (sem login no PJe)" for n in pje]
            else:
                for n in pje:
                    try:
                        enviar(n, ficha_pje(page, n))
                    except Exception as e:
                        falhas.append(f"{fmt_cnj(n)} ({str(e)[:80]})")
                ctx.close()
    print(f"\nFichas completadas: {ok}. Falhas: {len(falhas)}")
    for f in falhas:
        print("  -", f)


if __name__ == "__main__":
    main()

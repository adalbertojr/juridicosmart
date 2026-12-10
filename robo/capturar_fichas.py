"""Completa a ficha dos processos no JurídicoSmart com o que só aparece logado:
valor da causa e partes (eproc TJRS 1º/2º grau e PJe TRT4).

O site informa quais processos ainda estão sem valor da causa (/api/robo/pendentes);
o robô abre cada um no sistema certo e devolve os dados (/api/robo/complemento).

Uso:
  py capturar_fichas.py --cadastrar   (uma vez: usuário e senha do JurídicoSmart, guardados no Windows)
  py capturar_fichas.py [--visivel]
"""
import getpass
import re
import sys

import keyring
import requests
from playwright.sync_api import sync_playwright

import config
from login import abrir_sessao_assistida, avisar, esperar

SERVIDOR = "https://juridicosmart.onrender.com"


def credenciais():
    u = keyring.get_password(config.SERVICO_KEYRING, "juridicosmart:usuario")
    s = keyring.get_password(config.SERVICO_KEYRING, "juridicosmart:senha")
    if not (u and s):
        sys.exit("Rode antes:  py capturar_fichas.py --cadastrar")
    return u, s


def cadastrar():
    u = input("Usuário do JurídicoSmart: ").strip()
    s = getpass.getpass("Senha do JurídicoSmart: ").strip()
    keyring.set_password(config.SERVICO_KEYRING, "juridicosmart:usuario", u)
    keyring.set_password(config.SERVICO_KEYRING, "juridicosmart:senha", s)
    r = requests.get(f"{SERVIDOR}/api/robo/pendentes", auth=(u, s), timeout=90)
    print("OK, acesso confirmado." if r.ok else f"Atenção: o site respondeu {r.status_code}.")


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
    dados = {"fonte": "eproc TJRS (capa)"}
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
    dados = {"fonte": "PJe TRT4 (dados do processo)", "valor_causa": p.get("valorDaCausa")}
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
    if "--cadastrar" in sys.argv:
        return cadastrar()
    auth = credenciais()
    pend = requests.get(f"{SERVIDOR}/api/robo/pendentes", auth=auth, timeout=120).json()
    print(f"{len(pend)} processo(s) sem valor da causa confirmado.")
    eproc1 = [p["numero"] for p in pend if p["numero"][13:16] == "821" and not p["numero"].endswith("7000")]
    eproc2 = [p["numero"] for p in pend if p["numero"][13:16] == "821" and p["numero"].endswith("7000")]
    pje = [p["numero"] for p in pend if p["numero"][13:16] == "504"]
    outros = [p["numero"] for p in pend if p["numero"] not in eproc1 + eproc2 + pje]
    if outros:
        print("Sem robô para estes tribunais ainda:", ", ".join(fmt_cnj(n) for n in outros))
    ok, falhas = 0, []

    def enviar(n, dados):
        nonlocal ok
        r = requests.post(f"{SERVIDOR}/api/robo/complemento", json={"numero": n, **dados}, auth=auth, timeout=90)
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

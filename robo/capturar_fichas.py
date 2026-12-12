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
from pathlib import Path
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


# ------------------------------------------------------------------ petição inicial
def _texto_pdf_bytes(dados, max_paginas=80):
    import tempfile, os
    from pathlib import Path
    fd, caminho = tempfile.mkstemp(suffix=".pdf")
    os.close(fd)
    Path(caminho).write_bytes(dados)
    try:
        try:
            import pypdfium2 as pdfium
            doc = pdfium.PdfDocument(caminho)
            partes = []
            for i in range(min(len(doc), max_paginas)):
                pg = doc[i]; tp = pg.get_textpage()
                partes.append(tp.get_text_range()); tp.close(); pg.close()
            doc.close()
            return "\n".join(partes)
        except Exception:
            from pypdf import PdfReader
            return "\n".join((pg.extract_text() or "") for pg in PdfReader(caminho).pages[:max_paginas])
    finally:
        try:
            os.remove(caminho)
        except Exception:
            pass


def _html_texto(h):
    h = re.sub(r"(?is)<(script|style|head)[^>]*>.*?</\1>", " ", h)
    h = re.sub(r"(?i)<br\s*/?>|</p>|</div>|</tr>|</li>", "\n", h)
    import html as _h
    return re.sub(r"\n\s*\n+", "\n", _h.unescape(re.sub(r"<[^>]+>", " ", h)))


_COPIAS = {}
_DESTINO = {}  # número -> dados do processo (cliente, parte contrária, área) vindos da fila
CLIENTES = Path(r"G:\Drives compartilhados\Operacional\Clientes")
RESERVA = [Path(r"G:\Drives compartilhados\Operacional\RoboJuridico\Processos"), config.BASE / "processos"]
_SOCIET = r"\b(LTDA|ME|EPP|EIRELI|S\.?\s?A|SA|S/A|CIA|COMERCIO|INDUSTRIA|E|DE|DA|DO|DOS|DAS)\b"


def _norm(t):
    import unicodedata
    t = unicodedata.normalize("NFKD", t or "").encode("ascii", "ignore").decode().upper()
    t = re.sub(r"[^A-Z0-9 ]", " ", t)
    return re.sub(r"\s+", " ", re.sub(_SOCIET, " ", t)).strip()


def _parecido(a, b):
    """Mesma pessoa/empresa: as duas primeiras palavras significativas coincidem."""
    pa, pb = _norm(a).split(), _norm(b).split()
    if not pa or not pb:
        return False
    n = min(2, len(pa), len(pb))
    return pa[:n] == pb[:n]


def _sub(pasta, nome):
    try:
        return next((x for x in pasta.iterdir() if x.is_dir() and _parecido(x.name, nome)), None)
    except OSError:
        return None


def _contraria(info):
    if info.get("parte_contraria"):
        return info["parte_contraria"]
    lado = info.get("polo_passivo") if info.get("polo") == "autor" else info.get("polo_ativo") if info.get("polo") == "reu" else None
    return re.sub(r"\s*\([^)]*\)", "", (lado or "").split(";")[0]).strip() or None


def pasta_do_processo(numero):
    """Clientes/<CLIENTE>/<Trabalhista|Cível>/<parte adversa>/ — cria a da parte adversa se faltar."""
    info = _DESTINO.get(numero) or {}
    cli = _sub(CLIENTES, info.get("cliente") or "") if CLIENTES.exists() and info.get("cliente") else None
    adv = _contraria(info)
    if cli and adv:
        area_nome = "Trabalhista" if (info.get("area") == "trabalhista" or numero[13] == "5") else "Cível"
        area = next((x for x in cli.iterdir() if x.is_dir() and _norm(x.name) == _norm(area_nome)), None) or (cli / area_nome)
        destino = _sub(area, adv) if area.exists() else None
        if not destino:
            destino = area / re.sub(r'[<>:"/\\|?*]', "", adv).strip()[:80]
        return destino
    for base in RESERVA:  # sem cliente identificado: pasta provisória por número
        if base.parent.exists():
            return base / fmt_cnj(numero)
    return None


def salvar_copia(numero, dados, tipo):
    """Guarda o PDF na pasta do cliente, dentro da pasta da parte adversa."""
    nome = f"{fmt_cnj(numero)} - {'copia integral' if tipo == 'integral' else 'peticao inicial'}.pdf"
    pasta = pasta_do_processo(numero)
    if not pasta:
        return None
    try:
        pasta.mkdir(parents=True, exist_ok=True)
        (pasta / nome).write_bytes(dados)
        return str(pasta / nome)
    except OSError as e:
        log(f"  {fmt_cnj(numero)}: não consegui gravar a cópia ({e})")
        return None


def inicial_eproc(page, numero=None):
    """Na capa do eproc, abre o documento INIC do evento 1 (petição inicial)."""
    links = page.evaluate("""() => [...document.querySelectorAll('a')]
        .map(a => ({t: (a.innerText || '').trim(), h: a.href}))
        .filter(x => x.h && (/^INIC\\d*$/i.test(x.t) || /peti[çc][ãa]o inicial/i.test(x.t)))""")
    if not links:
        raise RuntimeError("documento INIC (petição inicial) não encontrado na capa")
    url = links[-1]["h"]  # eventos vêm do mais novo para o mais antigo: o último INIC é o do evento 1
    for _ in range(3):  # o eproc às vezes devolve uma página que embute o PDF
        r = page.context.request.get(url, timeout=120000)
        tipo = r.headers.get("content-type", "")
        corpo = r.body()
        if corpo[:4] == b"%PDF" or "pdf" in tipo:
            if numero:
                _COPIAS[numero] = (salvar_copia(numero, corpo, "inicial"), "inicial")
            return _texto_pdf_bytes(corpo)
        html = corpo.decode("utf-8", "ignore") if "utf" in tipo.lower() else corpo.decode("latin-1", "ignore")
        m = re.search(r"""<(?:iframe|embed|object)[^>]+(?:src|data)=["']([^"']+)["']""", html, re.I)
        if m:
            from urllib.parse import urljoin
            url = urljoin(url, m.group(1).replace("&amp;", "&"))
            continue
        return _html_texto(html)
    raise RuntimeError("não consegui abrir o arquivo da inicial")


def inicial_pje(page, numero):
    from pje_api import _get
    base = "https://pje.trt4.jus.br"
    achados = _get(page, f"{base}/pje-comum-api/api/pessoas/fisicas/advogados/numeroprocessos?numeroProcesso={fmt_cnj(numero)}")
    pid = achados[0]["idProcesso"]
    pdf = _get(page, f"{base}/pje-comum-api/api/processos/id/{pid}/documentos/agrupados?processoCompleto=true", True)
    if not pdf.startswith(b"%PDF"):
        raise RuntimeError("o PJe não devolveu o PDF do processo")
    _COPIAS[numero] = (salvar_copia(numero, pdf, "integral"), "integral")
    return _texto_pdf_bytes(pdf, max_paginas=60)  # a inicial está no começo dos autos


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
def processar(pend, tok):
    """Completa a ficha de cada processo da lista; falhas também são informadas ao site."""
    eproc1 = [p["numero"] for p in pend if p["numero"][13:16] == "821" and not p["numero"].endswith("7000")]
    eproc2 = [p["numero"] for p in pend if p["numero"][13:16] == "821" and p["numero"].endswith("7000")]
    pje = [p["numero"] for p in pend if p["numero"][13:16] == "504"]
    outros = [p["numero"] for p in pend if p["numero"] not in eproc1 + eproc2 + pje]
    precisa = {p["numero"] for p in pend if p.get("precisa_inicial")}
    precisa_copia = {p["numero"] for p in pend if p.get("precisa_copia")}
    _DESTINO.update({p["numero"]: p for p in pend})
    ok, falhas = 0, []

    def mandar_inicial(n, func):
        if n not in precisa and n not in precisa_copia:
            return
        try:
            texto = func()
            if n in precisa:
                r = requests.post(f"{SERVIDOR}/api/robo/inicial", headers=_hdr(tok), timeout=180,
                                  json={"numero": n, "texto": texto[:400000], "fonte": "eproc TJRS" if n[13] == "8" else "PJe TRT4"})
                log(f"  {fmt_cnj(n)}: inicial -> {r.status_code} {r.text[:120]}")
            arq, tipo = _COPIAS.pop(n, (None, None))
            if arq:
                requests.post(f"{SERVIDOR}/api/robo/copia", headers=_hdr(tok), timeout=60,
                              json={"numero": n, "arquivo": arq, "tipo": tipo})
                log(f"  {fmt_cnj(n)}: cópia guardada em {arq}")
        except Exception as e:
            log(f"  {fmt_cnj(n)}: inicial não baixada ({str(e)[:120]})")

    def enviar(n, dados):
        nonlocal ok
        r = requests.post(f"{SERVIDOR}/api/robo/complemento", json={"numero": n, **dados}, headers=_hdr(tok), timeout=90)
        log(f"  {fmt_cnj(n)}: valor {dados.get('valor_causa')} -> {r.status_code}")
        ok += r.ok and not dados.get("falha")

    def falhou(n, motivo):
        falhas.append(f"{fmt_cnj(n)} ({motivo})")
        try:
            enviar(n, {"falha": motivo})
        except Exception:
            pass

    for n in outros:
        falhou(n, "tribunal ainda não coberto pelo robô (ficha só com o Diário)")
    with sync_playwright() as pw:
        for sistema, lista in (("eproc", eproc1), ("eproc2g", eproc2)):
            if not lista:
                continue
            try:
                ctx, page, status = abrir_sessao_assistida(pw, sistema)
            except Exception as e:
                for n in lista:
                    falhou(n, f"login no {sistema} falhou: {str(e)[:80]}")
                continue
            log(f"[{sistema}] {status}")
            for n in lista:
                try:
                    enviar(n, ficha_eproc(page, n))
                    mandar_inicial(n, lambda: inicial_eproc(page, n))
                except Exception as e:
                    falhou(n, str(e)[:120])
            ctx.close()
        if pje:
            ctx, page = abrir_pje(pw)
            if not page:
                for n in pje:
                    falhou(n, "sem login no PJe (cartão/token da OAB)")
            else:
                for n in pje:
                    try:
                        enviar(n, ficha_pje(page, n))
                        mandar_inicial(n, lambda: inicial_pje(page, n))
                    except Exception as e:
                        falhou(n, str(e)[:120])
                ctx.close()
    log(f"Fichas completadas: {ok}. Falhas: {len(falhas)}")
    for f in falhas:
        log(f"  - {f}")


def log(msg):
    from datetime import datetime
    linha = f"{datetime.now():%d/%m %H:%M:%S} {msg}"
    print(linha, flush=True)
    try:
        with open(config.BASE / "logs" / "vigia.txt", "a", encoding="utf-8") as f:
            f.write(linha + "\n")
    except Exception:
        pass


def pendentes(tok, fila=False):
    r = requests.get(f"{SERVIDOR}/api/robo/pendentes" + ("?fila=1" if fila else ""), headers=_hdr(tok), timeout=120)
    if r.status_code == 401:
        keyring.delete_password(config.SERVICO_KEYRING, "juridicosmart:token")
        tok = parear()
        r = requests.get(f"{SERVIDOR}/api/robo/pendentes" + ("?fila=1" if fila else ""), headers=_hdr(tok), timeout=120)
    r.raise_for_status()
    return r.json(), tok


def enviar_tecnojuris(tok, dias=5):
    """Manda ao site o que a rotina das 8h leu no TecnoJuris (publicacoes.json), para o confronto com o Diário."""
    import json
    from datetime import date, timedelta
    from pathlib import Path
    pastas = [Path(r"G:\Drives compartilhados\Operacional\RoboJuridico"), config.BASE / "dados", config.DADOS / "tecnojuris"]
    controle = config.BASE / "logs" / "tecnojuris_enviados.json"
    try:
        enviados = json.loads(controle.read_text(encoding="utf-8"))
    except Exception:
        enviados = {}
    for k in range(dias):
        dia = (date.today() - timedelta(days=k)).isoformat()
        for base in pastas:
            arq = base / dia / "publicacoes.json"
            if not arq.exists():
                continue
            marca = f"{arq}|{arq.stat().st_mtime}"
            if enviados.get(str(arq)) == marca:
                continue
            try:
                itens = json.loads(arq.read_text(encoding="utf-8"))
                r = requests.post(f"{SERVIDOR}/api/robo/tecnojuris", json={"itens": itens}, headers=_hdr(tok), timeout=120)
                if r.ok:
                    enviados[str(arq)] = marca
                    log(f"TecnoJuris {dia}: {r.json().get('novas')} nova(s) de {len(itens)}")
            except Exception as e:
                log(f"[aviso] TecnoJuris {dia}: {str(e)[:120]}")
    try:
        controle.parent.mkdir(exist_ok=True)
        controle.write_text(json.dumps(enviados), encoding="utf-8")
    except Exception:
        pass


def vigiar():
    """Fica ligado: a cada minuto avisa o site que está vivo e atende o botão Capturar."""
    import time
    tok = token()
    log("Vigia ligado: atendendo o botão Capturar do JurídicoSmart.")
    while True:
        try:
            requests.get(f"{SERVIDOR}/api/robo/status?vigia=1", headers=_hdr(tok), timeout=120)
            enviar_tecnojuris(tok)
            pend, tok = pendentes(tok, fila=True)
            if pend:
                log(f"{len(pend)} processo(s) na fila de captura.")
                processar(pend, tok)
        except Exception as e:
            log(f"[aviso] {str(e)[:150]}")
        time.sleep(60)


def main():
    if "--vigiar" in sys.argv:
        return vigiar()
    tok = token()
    enviar_tecnojuris(tok)
    pend, tok = pendentes(tok, fila="--fila" in sys.argv)
    print(f"{len(pend)} processo(s) para completar/atualizar.")
    processar(pend, tok)


if __name__ == "__main__":
    main()

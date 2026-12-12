"""Diário de Justiça Eletrônico Nacional (DJEN/CNJ) — API pública, sem login.

Por número de processo traz todas as publicações, com órgão, classe, tipo de ato,
link para o documento e o cabeçalho de partes (AUTOR, RÉU, RECLAMANTE, ADVOGADO...),
que o DataJud não fornece.
"""
import html
import re

import requests

API = "https://comunicaapi.pje.jus.br/api/v1/comunicacao"
MEU_OAB = "70659"
MEU_NOME = "ADALBERTO BUENO"
UA = {"User-Agent": "Mozilla/5.0 (JuridicoSmart)"}

# papéis que indicam cada polo no cabeçalho das publicações
ATIVO = ("AUTOR", "RECLAMANTE", "REQUERENTE", "EXEQUENTE", "EMBARGANTE", "IMPETRANTE",
         "AGRAVANTE", "RECORRENTE", "APELANTE", "EMBARGADO_ATIVO", "CREDOR", "INVENTARIANTE")
PASSIVO = ("RÉU", "REU", "RECLAMADO", "RECLAMADA", "REQUERIDO", "REQUERIDA", "EXECUTADO",
           "EXECUTADA", "EMBARGADO", "EMBARGADA", "IMPETRADO", "AGRAVADO", "AGRAVADA",
           "RECORRIDO", "RECORRIDA", "APELADO", "APELADA", "DEVEDOR")


def texto_limpo(h):
    h = re.sub(r"(?is)<(style|script|head)[^>]*>.*?</\1>", " ", h or "")
    h = re.sub(r"(?i)<br\s*/?>|</p>|</tr>|</section>|</div>", "\n", h)
    h = html.unescape(re.sub(r"<[^>]+>", " ", h))
    h = re.sub(r"[ \t\xa0]+", " ", h)
    return re.sub(r"\n\s*\n+", "\n", h).strip()


def _cabecalho(h):
    """Pares (papel, nome) das tabelas de cabeçalho: <td>AUTOR</td><td>: NOME</td>."""
    pares = []
    for papel, nome in re.findall(r"(?is)<td[^>]*>\s*([^<]{2,40}?)\s*</td>\s*<td[^>]*>\s*:?\s*([^<]+?)\s*</td>", h or ""):
        papel = html.unescape(papel).strip().upper().rstrip(":")
        nome = html.unescape(nome).strip().lstrip(":").strip()
        if nome:
            pares.append((papel, nome))
    return pares


PAPEIS_TXT = ("RECLAMANTE", "RECLAMADO", "RECLAMADA", "AUTOR", "AUTORA", "RÉU", "REU", "RÉ", "REQUERENTE", "REQUERIDO",
              "REQUERIDA", "EXEQUENTE", "EXECUTADO", "EXECUTADA", "RECORRENTE", "RECORRIDO", "RECORRIDA",
              "AGRAVANTE", "AGRAVADO", "AGRAVADA", "EMBARGANTE", "EMBARGADO", "IMPETRANTE", "IMPETRADO",
              "APELANTE", "APELADO", "APELADA", "TERCEIRO INTERESSADO", "PERITO", "CUSTOS LEGIS",
              "ADVOGADO(A)", "ADVOGADO", "ADVOGADA", "PROCURADOR(A)", "PROCURADOR", "PROCURADORA",
              "RELATOR(A)", "RELATORA", "RELATOR", "INTERESSADO", "INTERESSADA")
RX_PAPEL_TXT = re.compile(r"(?<![A-Za-zÀ-ú])(" + "|".join(re.escape(x) for x in sorted(PAPEIS_TXT, key=len, reverse=True))
                          + r")\s*:\s*")


def _cabecalho_texto(h):
    """Cabeçalho em texto corrido (PJe/Justiça do Trabalho): 'RECLAMANTE: X RECLAMADO: Y E OUTROS (1) INTIMAÇÃO'."""
    t = texto_limpo(h)[:1500]
    ms = list(RX_PAPEL_TXT.finditer(t))
    pares = []
    for i, m in enumerate(ms):
        fim = ms[i + 1].start() if i + 1 < len(ms) else len(t)
        nome = t[m.end():fim]
        nome = re.split(r"\s+(?:INTIMA[ÇC][ÃA]O|NOTIFICA[ÇC][ÃA]O|CITA[ÇC][ÃA]O|EDITAL|Fica\s|Vistos|DESPACHO|DECIS[ÃA]O|SENTEN[ÇC]A|ATA\s|PODER\s+JUDICI)", nome)[0]
        oab = re.search(r"\(OAB[^)]{3,20}\)", nome)
        if oab:  # advogado: o nome termina na inscrição da OAB
            nome = nome[:oab.end()]
        else:
            nome = re.split(r"\s+(?:ATO\s+ORDINAT|EXTRATO|AC[ÓO]RD[ÃA]O|CERTID[ÃA]O)", nome)[0]
        nome = re.sub(r"\s+E\s+OUTROS\s*\(\d+\)\s*$", "", nome.strip(), flags=re.I).strip(" .;-")
        if 2 < len(nome) < 150:
            pares.append((m.group(1).upper(), nome))
    return pares


def _papel_adv(papel):
    return papel.startswith(("ADVOGAD", "PROCURADOR"))


def _adv_djen(a):
    adv = a.get("advogado") or {}
    if not adv.get("nome"):
        return None
    num = re.sub(r"\D", "", str(adv.get("numero_oab", "")))
    uf = re.sub(r"[^A-Z]", "", str(adv.get("uf_oab", "")).upper())[:2]
    return f"{adv['nome']} (OAB {uf}{num.zfill(6)})" if num else adv["nome"]


def _norm(n):
    return re.sub(r"\W+", " ", (n or "").upper()).strip()


def partes_com_advogados(texto, raws=()):
    """Partes da publicação, cada uma com os advogados vinculados a ela.
    1º o cabeçalho (o advogado vem logo abaixo da parte que representa);
    2º o Diário: cada comunicação traz o destinatário e os advogados dele."""
    pares = _cabecalho(texto) or _cabecalho_texto(texto)
    partes = []
    for papel, nome in pares:
        if _papel_adv(papel):
            if partes:
                if _chave_adv(nome) not in {_chave_adv(x) for x in partes[-1]["advogados"]}:
                    partes[-1]["advogados"].append(nome)
        elif papel.startswith(("RELATOR", "JUIZ", "MAGISTRAD")):
            continue
        else:
            partes.append({"papel": papel.title(), "nome": nome, "advogados": []})
    for raw in raws or ():
        partes = mesclar_partes(partes, _partes_raw(raw))
    return partes


def _partes_raw(raw):
    advs = [x for x in (_adv_djen(a) for a in raw.get("destinatarioadvogados") or []) if x]
    out = []
    for d in raw.get("destinatarios") or []:
        if d.get("nome"):
            out.append({"papel": "Polo ativo" if d.get("polo") == "A" else "Polo passivo" if d.get("polo") == "P" else "Parte",
                        "nome": d["nome"].strip(), "advogados": list(advs) if len(raw.get("destinatarios") or []) == 1 else []})
    return out


def mesclar_partes(base, novas):
    """Junta partes de outra comunicação da mesma intimação, sem duplicar parte nem advogado."""
    base = [dict(p, advogados=list(p.get("advogados") or [])) for p in (base or []) if isinstance(p, dict)]
    for n in novas or []:
        alvo = next((p for p in base if _norm(p["nome"]) == _norm(n["nome"]) or
                     (_norm(n["nome"]) and _norm(p["nome"]).startswith(_norm(n["nome"])))), None)
        if not alvo:
            alvo = {"papel": n["papel"], "nome": n["nome"], "advogados": []}
            if alvo["papel"] in ("Polo ativo", "Polo passivo"):  # usa o rótulo do cabeçalho, se houver
                lado = "ativo" if alvo["papel"] == "Polo ativo" else "passivo"
                rot = next((p["papel"] for p in base if _polo(p["papel"].upper()) == lado), None)
                alvo["papel"] = rot or alvo["papel"]
            base.append(alvo)
        for a in n.get("advogados") or []:
            if _chave_adv(a) not in {_chave_adv(x) for x in alvo["advogados"]}:
                alvo["advogados"].append(a)
    return base


def _polo(papel):
    p = papel.replace("(A)", "").replace("(S)", "").strip()
    if p in ("RÉ", "RÉU", "REU"):
        return "passivo"
    if any(p.startswith(x) for x in ATIVO):
        return "ativo"
    if any(p.startswith(x) for x in PASSIVO):
        return "passivo"
    return None


def _chave_adv(nome):
    m = re.search(r"OAB\s*([A-Z]{2})\s*0*(\d+)", nome.upper())
    return f"{m.group(1)}{m.group(2)}" if m else nome.upper()


RX_VALOR = re.compile(r"valor\s+(?:da\s+causa|atribu[ií]do\s+[àa]\s+causa)[^\n$]{0,40}?R\$\s*([\d.]+,\d{2})", re.I)


def valor_causa(textos):
    """Última menção ao valor da causa nas publicações (vale a retificação mais recente)."""
    achado = (None, None)
    for data, t in textos:  # textos em ordem cronológica
        ms = RX_VALOR.findall(t or "")
        if ms:
            achado = (float(ms[-1].replace(".", "").replace(",", ".")), data)
    return achado


def buscar(numero, max_paginas=10):
    itens = []
    for pag in range(1, max_paginas + 1):
        r = requests.get(API, params={"numeroProcesso": numero, "itensPorPagina": 100, "pagina": pag},
                         headers=UA, timeout=30)
        r.raise_for_status()
        j = r.json()
        lote = j.get("items") or []
        itens += lote
        if len(lote) < 100 or len(itens) >= (j.get("count") or 0):
            break
    return itens


def montar(itens):
    """Resumo para a ficha + lista de publicações."""
    if not itens:
        return None
    itens = sorted(itens, key=lambda i: i.get("data_disponibilizacao") or "", reverse=True)
    ativo, passivo, advs, outros = {}, {}, {}, {}
    for it in itens:
        for papel, nome in (_cabecalho(it.get("texto")) or _cabecalho_texto(it.get("texto"))):
            if papel.startswith("ADVOGAD") or papel.startswith("PROCURADOR"):
                advs.setdefault(_chave_adv(nome), nome)
            elif papel.startswith(("RELATOR", "JUIZ", "MAGISTRAD")):
                continue
            else:
                polo = _polo(papel)
                alvo = ativo if polo == "ativo" else passivo if polo == "passivo" else outros
                alvo.setdefault(nome, papel.title())
        for d in it.get("destinatarios") or []:
            nome = (d.get("nome") or "").strip()
            if not nome or nome in ativo or nome in passivo:
                continue
            rot_a = next(iter(ativo.values()), "Polo ativo")
            rot_p = next(iter(passivo.values()), "Polo passivo")
            if d.get("polo") == "A":
                ativo[nome] = rot_a
            elif d.get("polo") == "P":
                passivo[nome] = rot_p
        for a in it.get("destinatarioadvogados") or []:
            adv = a.get("advogado") or {}
            if adv.get("nome"):
                num = re.sub(r"\D", "", str(adv.get("numero_oab", "")))
                uf = re.sub(r"[^A-Z]", "", str(adv.get("uf_oab", "")).upper())[:2]
                nome = f"{adv['nome']} (OAB {uf}{num.zfill(6)})"
                advs.setdefault(_chave_adv(nome), nome)

    # quem o escritório representa: o advogado vem logo abaixo da parte no cabeçalho
    nosso_polo, nosso_cliente = None, None
    for it in itens:
        ultima = (None, None)
        for papel, nome in _cabecalho(it.get("texto")):
            if papel.startswith("ADVOGAD"):
                if MEU_OAB in re.sub(r"\D", "", nome) or MEU_NOME in nome.upper():
                    if ultima[0] and not nosso_polo:
                        nosso_polo, nosso_cliente = ultima
            elif _polo(papel):
                ultima = (_polo(papel), nome)
        if nosso_polo:
            break
    if not nosso_polo:  # alternativa: destinatários das intimações dirigidas ao escritório
        for it in itens:
            if any(MEU_OAB == str((a.get("advogado") or {}).get("numero_oab", "")).lstrip("0")
                   for a in it.get("destinatarioadvogados") or []):
                ds = it.get("destinatarios") or []
                if len(ds) == 1 and ds[0].get("polo") in ("A", "P"):
                    nosso_polo = "ativo" if ds[0]["polo"] == "A" else "passivo"
                    nosso_cliente = ds[0].get("nome")
                    break

    atua = any(MEU_OAB == re.sub(r"\D", "", str((a.get("advogado") or {}).get("numero_oab", ""))).lstrip("0")
               for it in itens for a in (it.get("destinatarioadvogados") or []))
    trabalhista = any((it.get("siglaTribunal") or "").startswith("TRT") or (it.get("siglaTribunal") == "TST")
                      for it in itens)
    if not nosso_polo and atua and trabalhista and passivo:
        nosso_polo = "passivo"
        nosso_cliente = next(iter(passivo)) if len(passivo) == 1 else None
        polo_presumido = True
    else:
        polo_presumido = False

    rec = itens[0]
    publicacoes = [{
        "id": str(i.get("id")),
        "data": i.get("data_disponibilizacao"),
        "tribunal": i.get("siglaTribunal"),
        "orgao": i.get("nomeOrgao"),
        "tipo": i.get("tipoDocumento") or i.get("tipoComunicacao"),
        "texto": texto_limpo(i.get("texto"))[:6000],
        "link": i.get("link"),
        "destinatarios": ", ".join(d.get("nome", "") for d in (i.get("destinatarios") or [])),
    } for i in itens]

    valor, valor_data = valor_causa(sorted(((p["data"], p["texto"]) for p in publicacoes), key=lambda x: x[0] or ""))
    fmt = lambda d: "; ".join(f"{n} ({p})" if p else n for n, p in d.items()) or None
    return {
        "orgao": rec.get("nomeOrgao"),
        "classe": (rec.get("nomeClasse") or "").capitalize() or None,
        "tribunal": rec.get("siglaTribunal"),
        "polo_ativo": fmt(ativo),
        "polo_passivo": fmt(passivo),
        "outros_participantes": fmt(outros),
        "advogados": "; ".join(advs.values()) or None,
        "valor_causa": valor,
        "valor_causa_fonte": f"DJEN, publicação de {valor_data}" if valor else None,
        "nosso_polo": nosso_polo,
        "polo_presumido": polo_presumido,
        "nosso_cliente": nosso_cliente,
        "publicacoes": publicacoes,
    }


def consultar(numero):
    return montar(buscar(numero))

"""Consulta à API Pública do DataJud (CNJ) e montagem da ficha do processo.

O DataJud traz classe, assuntos, órgão, sistema, grau e movimentações.
NÃO traz partes nem valor da causa: esses campos são preenchidos à mão
(ou, numa fase seguinte, pelo robô lendo os autos no eproc/PJe).
"""
import os
import re

import requests

# Chave pública divulgada pelo CNJ em https://datajud-wiki.cnj.jus.br/api-publica/acesso
# Se o CNJ trocar, basta definir DATAJUD_API_KEY no Render.
DATAJUD_KEY = os.environ.get(
    "DATAJUD_API_KEY",
    "cDZHYzlZa0JadVREZDJCendQbXY6SkJlTzNjLV9TRENyQk1RdnFKZGRQdw==")
BASE = "https://api-publica.datajud.cnj.jus.br"

UF_TJ = {
    "01": "ac", "02": "al", "03": "ap", "04": "am", "05": "ba", "06": "ce", "07": "dft",
    "08": "es", "09": "go", "10": "ma", "11": "mt", "12": "ms", "13": "mg", "14": "pa",
    "15": "pb", "16": "pr", "17": "pe", "18": "pi", "19": "rj", "20": "rn", "21": "rs",
    "22": "ro", "23": "rr", "24": "sc", "25": "se", "26": "sp", "27": "to",
}

GRAU_NOME = {"G1": "1º grau", "G2": "2º grau", "JE": "Juizado", "TR": "Turma Recursal",
             "SUP": "Tribunal Superior", "GS": "Tribunal Superior"}


def limpar_numero(numero):
    n = re.sub(r"\D", "", numero or "")
    if len(n) != 20:
        raise ValueError("O número CNJ precisa ter 20 dígitos (NNNNNNN-DD.AAAA.J.TR.OOOO).")
    return n


def formatar(n):
    n = re.sub(r"\D", "", n or "")
    if len(n) != 20:
        return n
    return f"{n[:7]}-{n[7:9]}.{n[9:13]}.{n[13]}.{n[14:16]}.{n[16:]}"


def info_numero(n):
    """Deduz justiça, área e os índices do DataJud a consultar (1º/2º grau + superior)."""
    j, tr = n[13], n[14:16]
    if j == "5":
        if tr == "00":
            return {"area": "trabalhista", "tribunal": "TST", "indices": ["tst"]}
        return {"area": "trabalhista", "tribunal": f"TRT{int(tr)}",
                "indices": [f"trt{int(tr)}", "tst"]}
    if j == "8":
        uf = UF_TJ.get(tr)
        if not uf:
            raise ValueError("Código de tribunal estadual não reconhecido.")
        return {"area": "civel", "tribunal": f"TJ{uf.upper()}",
                "indices": [f"tj{uf}", "stj"]}
    if j == "4":
        return {"area": "civel", "tribunal": f"TRF{int(tr)}", "indices": [f"trf{int(tr)}", "stj"]}
    if j == "3":
        return {"area": "civel", "tribunal": "STJ", "indices": ["stj"]}
    raise ValueError("Ramo da Justiça não suportado no piloto (só estadual, federal e trabalho).")


WIKI = "https://datajud-wiki.cnj.jus.br/api-publica/acesso/"


def renovar_chave():
    """O CNJ troca a chave sem aviso: relê a página oficial e usa a chave publicada lá."""
    global DATAJUD_KEY
    try:
        t = requests.get(WIKI, timeout=20).text
        m = re.search(r"APIKey\s+([A-Za-z0-9+/=]{30,})", t)
        if m and m.group(1) != DATAJUD_KEY:
            DATAJUD_KEY = m.group(1)
            return True
    except Exception:
        pass
    return False


def _post(indice, n):
    return requests.post(f"{BASE}/api_publica_{indice}/_search",
                         headers={"Authorization": f"APIKey {DATAJUD_KEY}", "Content-Type": "application/json"},
                         json={"query": {"match": {"numeroProcesso": n}}, "size": 20}, timeout=30)


def _buscar(indice, n):
    r = _post(indice, n)
    if r.status_code == 401 and renovar_chave():
        r = _post(indice, n)
    if r.status_code == 401:
        raise RuntimeError("chave pública do DataJud invalidada pelo CNJ (aguardando nova chave na wiki)")
    r.raise_for_status()
    return [h["_source"] for h in r.json().get("hits", {}).get("hits", [])]


def montar_ficha(n, hits, tribunal_padrao=None):
    """Transforma os registros do DataJud (um por grau/índice) numa ficha única."""
    if not hits:
        return None
    ordem = {"G1": 1, "JE": 1, "G2": 2, "TR": 2, "SUP": 3, "GS": 3}
    hits = sorted(hits, key=lambda h: (ordem.get(h.get("grau"), 0),
                                       h.get("dataHoraUltimaAtualizacao") or ""))
    base = next((h for h in hits if h.get("grau") in ("G1", "JE")), hits[0])
    atual = hits[-1]

    movimentos = []
    for h in hits:
        for m in h.get("movimentos") or []:
            comp = "; ".join(
                f"{c.get('nome') or c.get('descricao') or ''}".strip()
                for c in (m.get("complementosTabelados") or []) if c)
            movimentos.append({
                "grau": h.get("grau"),
                "data_hora": m.get("dataHora"),
                "codigo": m.get("codigo"),
                "nome": m.get("nome"),
                "complemento": comp or None,
            })
    movimentos.sort(key=lambda m: m["data_hora"] or "", reverse=True)
    ultima = movimentos[0] if movimentos else None

    return {
        "numero": n,
        "tribunal": atual.get("tribunal") or tribunal_padrao,
        "sistema": (atual.get("sistema") or {}).get("nome"),
        "grau": GRAU_NOME.get(atual.get("grau"), atual.get("grau")),
        "classe": (atual.get("classe") or base.get("classe") or {}).get("nome"),
        "assuntos": ", ".join(a.get("nome", "") for a in (base.get("assuntos") or [])
                              if isinstance(a, dict) and a.get("nome")),
        "orgao": (atual.get("orgaoJulgador") or {}).get("nome"),
        "data_ajuizamento": _data_ajuiz(base.get("dataAjuizamento")),
        "ultima_movimentacao": ultima["nome"] if ultima else None,
        "ultima_movimentacao_data": ultima["data_hora"] if ultima else None,
        "movimentos": movimentos,
    }


def _data_ajuiz(v):
    if not v:
        return None
    v = str(v)
    if re.fullmatch(r"\d{14}", v):  # formato AAAAMMDDhhmmss
        return f"{v[:4]}-{v[4:6]}-{v[6:8]}"
    return v[:10]


def consultar(numero):
    n = limpar_numero(numero)
    info = info_numero(n)
    hits, erros = [], []
    for indice in info["indices"]:
        try:
            hits += _buscar(indice, n)
        except Exception as e:  # um índice fora do ar não pode derrubar a ficha
            erros.append(f"{indice}: {e}")
    ficha = montar_ficha(n, hits, info["tribunal"])
    return {"info": info, "ficha": ficha, "erros": erros}

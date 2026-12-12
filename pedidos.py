"""Extração dos pedidos da petição inicial (sem IA: regras de texto).

Acha a seção de pedidos (normalmente perto do fim, antes de "Dá-se à causa"),
separa os itens (a), b), 1., I -, -) e lê o valor em R$ de cada um.
O resultado é uma sugestão: o advogado confere e ajusta na ficha.
"""
import re
import unicodedata

INICIO = [
    r"d[oa]s?\s+pedidos?", r"d[oa]s?\s+requerimentos?", r"dos\s+pedidos\s+e\s+requerimentos",
    r"ante\s+o\s+exposto", r"diante\s+do\s+exposto", r"isto\s+posto", r"posto\s+isso", r"pelo\s+exposto",
    r"(?m)^\s*pedidos?\s*:?\s*$", r"em\s+face\s+do\s+exposto", r"face\s+ao\s+exposto", r"ex\s+positis", r"requer(?:-se)?\s*:",
]
FIM = [
    r"d[aá]-se\s+(?:a\s+)?(?:presente\s+)?(?:causa|a[cç][aã]o)\s+o\s+valor", r"d[aá]-se\s+[àa]\s+causa",
    r"valor\s+da\s+causa\s*[:\-]", r"atribui-se\s+[àa]\s+causa", r"nestes\s+termos", r"termos\s+em\s+que",
    r"pede\s+deferimento", r"protesta\s+(?:por|provar)",
]
RX_VALOR = re.compile(r"R\$\s*([\d.]+,\d{2})")
RX_ITEM = re.compile(
    r"(?m)^\s*(?:(?:[a-z]{1,2}|\d{1,3}(?:\.\d{1,2})?|[ivxlc]{1,6})\s*[\)\.\-–]|[-•–▪●]\s)\s*", re.I)


def _norm(t):
    t = unicodedata.normalize("NFC", t or "")
    t = t.replace("\r", "\n").replace("\xa0", " ")
    t = re.sub(r"[ \t]+", " ", t)
    return re.sub(r"\n\s*\n+", "\n", t)


def _num(v):
    return float(v.replace(".", "").replace(",", "."))


def secao_pedidos(texto):
    """Recorta o trecho dos pedidos. Usa o último título de pedidos antes do fecho."""
    t = _norm(texto)
    baixo = t.lower()
    # fecho: primeira ocorrência de "dá-se à causa"/"termos em que" depois da metade do texto
    meio = len(t) // 3 if len(t) > 3000 else 0
    fins = [m.start() for p in FIM for m in re.finditer(p, baixo) if m.start() > meio]
    fim = min(fins) if fins else len(t)
    inicios = [m.end() for p in INICIO for m in re.finditer(p, baixo[:fim])]
    if not inicios:
        return None
    # prefere o título explícito de pedidos; senão a última fórmula de conclusão
    explicitos = [m.end() for m in re.finditer(r"(?m)^\s*(?:\d+[\.\-\)]?\s*|[ivx]+\s*[\.\-–]\s*)?(?:d[oa]s?\s+)?(?:pedidos?|requerimentos?)\b[^\n]{0,30}$", baixo[:fim])]
    ini = explicitos[-1] if explicitos else max(i for i in inicios)
    trecho = t[ini:fim].strip()
    return trecho if len(trecho) > 20 else None


def _itens(trecho):
    marcas = [m.start() for m in RX_ITEM.finditer(trecho)]
    if len(marcas) >= 2:
        partes = [trecho[a:b] for a, b in zip(marcas, marcas[1:] + [len(trecho)])]
    else:  # sem marcadores: cada linha com valor é um pedido
        partes = [l for l in trecho.split("\n") if RX_VALOR.search(l)] or [trecho]
    return [p.strip() for p in partes if p.strip()]


def _limpa(desc):
    desc = RX_ITEM.sub("", desc, count=1)
    # tira o valor do fim da descrição ("– R$ 6.120,50", "no valor de R$ 10.000,00", ".... R$ 12.000,00")
    desc = re.sub(r"[\s\.\-–:,]*(?:(?:no|pelo)\s+(?:valor|montante)\s+(?:de\s+)?|estimad[oa]s?\s+em\s+|no\s+montante\s+de\s+)?R\$\s*[\d.]+,\d{2}\s*[;.,]?\s*$", "", desc.strip(), flags=re.I)
    desc = re.sub(r"\s+", " ", desc).strip(" ;.,:-–")
    return desc


def extrair(texto):
    """Lista de {ordem, descricao, valor} + valor da causa e trecho usado."""
    trecho = secao_pedidos(texto)
    valor_causa = None
    m = re.search(r"(?:d[aá]-se|atribui-se|valor\s+da\s+causa)[^\n$]{0,60}?R\$\s*([\d.]+,\d{2})",
                  _norm(texto), re.I)
    if m:
        valor_causa = _num(m.group(1))
    if not trecho:
        return {"pedidos": [], "valor_causa": valor_causa, "trecho": None}
    pedidos = []
    for parte in _itens(trecho):
        valores = RX_VALOR.findall(parte)
        desc = _limpa(parte)
        if len(desc) < 8:
            continue
        # pedidos genéricos de rito (citação, provas, justiça gratuita) entram, mas sem valor
        pedidos.append({
            "ordem": len(pedidos) + 1,
            "descricao": desc[:600],
            "valor": _num(valores[-1]) if valores else None,
        })
    return {"pedidos": pedidos, "valor_causa": valor_causa, "trecho": trecho[:20000]}

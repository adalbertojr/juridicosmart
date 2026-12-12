"""Contagem de prazos conforme as regras do escritório.

- Base: data de PUBLICAÇÃO no Diário (a que o TecnoJuris informa), nunca a data do eproc/PJe.
- O prazo começa no primeiro dia útil seguinte à publicação.
- Dias úteis: sábado, domingo e o recesso forense (20/12 a 20/01, art. 220 do CPC e art. 775-A da CLT)
  deixam de contar; feriados são ignorados de propósito, para errar sempre para o lado seguro.
- Prazo interno (o que vai para a agenda): 1 dia útil antes do vencimento.
- Cível (Tema 1.180/STJ): se houver ciência pelo portal, calcula também o vencimento por essa data;
  o prazo interno usa o vencimento que cair primeiro.
"""
from datetime import date, timedelta


def _d(v):
    if isinstance(v, date):
        return v
    return date.fromisoformat(str(v)[:10])


def em_recesso(d):
    return (d.month == 12 and d.day >= 20) or (d.month == 1 and d.day <= 20)


def eh_util(d):
    return d.weekday() < 5 and not em_recesso(d)


def dia_de_semana_anterior(d):
    """Para o prazo interno: a véspera útil, sem pular o recesso (pode-se peticionar nele)."""
    d = d - timedelta(days=1)
    while d.weekday() >= 5:
        d -= timedelta(days=1)
    return d


def proximo_util(d):
    d = d + timedelta(days=1)
    while not eh_util(d):
        d += timedelta(days=1)
    return d


def util_anterior(d):
    d = d - timedelta(days=1)
    while not eh_util(d):
        d -= timedelta(days=1)
    return d


def vencimento(data_base, dias, contagem="uteis"):
    """Vencimento contando a partir do dia seguinte a data_base."""
    base = _d(data_base)
    dias = int(dias)
    if dias < 1:
        raise ValueError("prazo deve ter ao menos 1 dia")
    if contagem == "corridos":
        v = base + timedelta(days=dias)
        while not eh_util(v):  # vencimento em fim de semana prorroga
            v += timedelta(days=1)
        return v
    d = base
    for _ in range(dias):
        d = proximo_util(d)
    return d


def calcular(data_publicacao, dias, contagem="uteis", data_portal=None):
    venc = vencimento(data_publicacao, dias, contagem)
    venc_portal = vencimento(data_portal, dias, contagem) if data_portal else None
    mais_cedo = min(venc, venc_portal) if venc_portal else venc
    return {
        "vencimento": venc.isoformat(),
        "vencimento_portal": venc_portal.isoformat() if venc_portal else None,
        "prazo_interno": dia_de_semana_anterior(mais_cedo).isoformat(),
    }

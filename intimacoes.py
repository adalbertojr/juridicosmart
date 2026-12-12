"""Intimações do Diário de Justiça Eletrônico Nacional (DJEN): formatação e sugestão de tratamento.

A sugestão é feita por regras de texto (sem IA): tipo de ato, prazo (o que o texto disser tem
prioridade sobre o prazo padrão do tipo), audiência (data, hora, local) e endereço quando houver.
O advogado confere e confirma ou altera.
"""
import hashlib
import html
import re
import unicodedata
from datetime import date, timedelta

import djen


# ------------------------------------------------------------------ tipos de ato (carga inicial)
# nome, dias, contagem, área (trabalhista|civel|ambas), instância a que o ato leva (2|3|None), audiência
TIPOS_PADRAO = [
    ("Manifestação", 5, "uteis", "ambas", None, 0),
    ("Manifestação sobre cálculos", 8, "uteis", "trabalhista", None, 0),
    ("Impugnação aos cálculos / sentença de liquidação", 5, "uteis", "trabalhista", None, 0),
    ("Embargos à execução", 5, "uteis", "trabalhista", None, 0),
    ("Contestação", 15, "uteis", "civel", None, 0),
    ("Réplica", 15, "uteis", "civel", None, 0),
    ("Quesitos e assistente técnico", 15, "uteis", "ambas", None, 0),
    ("Especificação de provas", 5, "uteis", "ambas", None, 0),
    ("Razões finais", 5, "uteis", "ambas", None, 0),
    ("Embargos de declaração", 5, "uteis", "ambas", None, 0),
    ("Contrarrazões a embargos de declaração", 5, "uteis", "ambas", None, 0),
    ("Recurso Ordinário", 8, "uteis", "trabalhista", 2, 0),
    ("Contrarrazões ao Recurso Ordinário", 8, "uteis", "trabalhista", 2, 0),
    ("Recurso Adesivo (trabalhista)", 8, "uteis", "trabalhista", 2, 0),
    ("Agravo de Petição", 8, "uteis", "trabalhista", 2, 0),
    ("Contraminuta ao Agravo de Petição", 8, "uteis", "trabalhista", 2, 0),
    ("Recurso de Revista", 8, "uteis", "trabalhista", 3, 0),
    ("Contrarrazões ao Recurso de Revista", 8, "uteis", "trabalhista", 3, 0),
    ("Agravo de Instrumento em Recurso de Revista", 8, "uteis", "trabalhista", 3, 0),
    ("Apelação", 15, "uteis", "civel", 2, 0),
    ("Contrarrazões de Apelação", 15, "uteis", "civel", 2, 0),
    ("Agravo de Instrumento (cível)", 15, "uteis", "civel", 2, 0),
    ("Agravo Interno", 15, "uteis", "civel", None, 0),
    ("Recurso Especial", 15, "uteis", "civel", 3, 0),
    ("Recurso Extraordinário", 15, "uteis", "ambas", 3, 0),
    ("Contrarrazões a Recurso Especial/Extraordinário", 15, "uteis", "civel", 3, 0),
    ("Impugnação ao cumprimento de sentença", 15, "uteis", "civel", None, 0),
    ("Pagamento / cumprimento voluntário", 15, "uteis", "civel", None, 0),
    ("Depósito / pagamento (trabalhista)", 8, "uteis", "trabalhista", None, 0),
    ("Audiência", 0, "uteis", "ambas", None, 1),
    ("Sessão de julgamento (pauta)", 0, "uteis", "ambas", None, 1),
    ("Perícia (comparecimento)", 0, "uteis", "ambas", None, 1),
    ("Ciência (sem prazo)", 0, "uteis", "ambas", None, 0),
]


# ------------------------------------------------------------------ utilidades
def _sem_acento(t):
    return "".join(c for c in unicodedata.normalize("NFD", t or "") if unicodedata.category(c) != "Mn").lower()


def proximo_util(d):
    d = d + timedelta(days=1)
    while d.weekday() >= 5:
        d += timedelta(days=1)
    return d


def data_publicacao(disponibilizacao):
    """Lei 11.419/2006, art. 4º, §3º: publicação = 1º dia útil seguinte à disponibilização."""
    d = date.fromisoformat(str(disponibilizacao)[:10])
    return proximo_util(d).isoformat()


NUMEROS_EXTENSO = {"um": 1, "uma": 1, "dois": 2, "duas": 2, "tres": 3, "quatro": 4, "cinco": 5, "seis": 6,
                   "sete": 7, "oito": 8, "nove": 9, "dez": 10, "onze": 11, "doze": 12, "quinze": 15,
                   "vinte": 20, "trinta": 30}


def prazo_no_texto(t):
    """'prazo de 5 (cinco) dias', 'no prazo de cinco dias', 'em 10 dias', 'prazo legal'."""
    s = _sem_acento(t)
    m = re.search(r"prazo\s+(?:comum\s+|sucessivo\s+|improrrogavel\s+)?(?:de\s+)?(?:(\d{1,3})|([a-z]+))\s*(?:\(\s*[a-z\d]+\s*\)\s*)?(?:dias|dia)\b", s)
    if not m:
        m = re.search(r"\b(?:em|no prazo de|dentro de)\s+(\d{1,3})\s*(?:\([a-z]+\)\s*)?dias", s)
        if m:
            return int(m.group(1))
        return None
    if m.group(1):
        return int(m.group(1))
    return NUMEROS_EXTENSO.get(m.group(2))


RX_AUD = re.compile(
    r"audi[eê]ncia[^.\n]{0,160}?(?:dia|em|para)\s+(\d{1,2})[/.](\d{1,2})[/.](\d{2,4})"
    r"(?:[^.\n]{0,25}?(?:[àa]s?|,)\s*(\d{1,2})\s*(?:h|:)\s*(\d{2})?)?", re.I)


def audiencia_no_texto(t):
    m = RX_AUD.search(t or "")
    if not m:
        return None
    d, mo, a, h, mi = m.groups()
    a = int(a) + (2000 if len(a) == 2 else 0)
    try:
        dia = date(a, int(mo), int(d)).isoformat()
    except ValueError:
        return None
    hora = f"{int(h):02d}:{int(mi or 0):02d}" if h else None
    modo = None
    s = _sem_acento(t)
    if re.search(r"telepresencial|videoconferencia|zoom|teams|google meet|virtual", s):
        modo = "telepresencial"
    elif "presencial" in s:
        modo = "presencial"
    link = re.search(r"https?://\S*(?:zoom|teams|meet|webex)\S*", t or "", re.I)
    return {"data": dia, "hora": hora, "modo": modo, "link": link.group(0) if link else None}


MESES = {"janeiro": 1, "fevereiro": 2, "marco": 3, "abril": 4, "maio": 5, "junho": 6, "julho": 7, "agosto": 8,
         "setembro": 9, "outubro": 10, "novembro": 11, "dezembro": 12}


def data_por_extenso(t):
    """'26 (vinte e seis) de novembro de 2025' ou '26 de novembro de 2025'."""
    m = re.search(r"(\d{1,2})\s*(?:\([^)]*\)\s*)?de\s+([a-z]+)\s+de\s+(\d{4})", _sem_acento(t))
    if not m or m.group(2) not in MESES:
        return None
    try:
        return date(int(m.group(3)), MESES[m.group(2)], int(m.group(1))).isoformat()
    except ValueError:
        return None


def endereco_no_texto(t):
    m = re.search(r"(?:endere[çc]o|local(?:\s+da\s+audi[eê]ncia)?)\s*:\s*([^\n]{10,180})", t or "", re.I)
    if m:
        return m.group(1).strip(" .;")
    m = re.search(r"((?:Rua|Avenida|Av\.|Praça|Travessa|Rodovia)\s[^\n]{5,120}?(?:CEP\s*[\d.\-]{8,10}|\d{5}-?\d{3}))", t or "")
    return m.group(1).strip() if m else None


# ------------------------------------------------------------------ classificação
def sugerir(texto, tipo_documento, area, polo=None):
    """Retorna {tipo, dias_texto, motivo, audiencia, endereco, confianca}."""
    s = _sem_acento(texto)
    doc = _sem_acento(tipo_documento)
    trab = area == "trabalhista"
    aud = audiencia_no_texto(texto)
    dias = prazo_no_texto(texto)
    end = endereco_no_texto(texto)

    def r(tipo, motivo, conf="media"):
        return {"tipo": tipo, "dias_texto": 0 if tipo.startswith("Ciência") else dias, "motivo": motivo, "audiencia": aud if tipo in ("Audiência", "Perícia (comparecimento)") else None,
                "endereco": end, "confianca": conf}

    trib_sup = re.search(r"desta corte|tribunal superior do trabalho|\bdo tst\b|sumula n\.?\s*o?\s*\d+ desta", s)
    if re.search(r"pauta de julgamento|julgara,? em sua proxima sessao|sessao (?:virtual|de julgamento|ordinaria)[^.]{0,80}(?:julgara|julgamento)", s):
        dia = (aud or {}).get("data") or data_por_extenso(texto)
        sessao = {"data": dia, "hora": (aud or {}).get("hora"), "modo": "virtual" if "virtual" in s else None, "link": None}
        out = r("Sessão de julgamento (pauta)", "processo incluído em pauta: ver se cabe sustentação oral/memoriais", "alta")
        out["audiencia"] = sessao if dia else None
        return out
    # ordem dirigida só à parte contrária: para nós é ciência
    ao_ativo = re.search(r"intime-se (?:a parte (?:credora|exequente|autora)|o (?:credor|exequente|autor)\b)", s)
    ao_passivo = re.search(r"intime-se (?:a parte (?:devedora|executada|re|requerida)\b|o (?:devedor|executado|reu|requerido)\b)", s)
    if (polo == "reu" and ao_ativo and not ao_passivo) or (polo == "autor" and ao_passivo and not ao_ativo):
        return r("Ciência (sem prazo)", "a ordem é dirigida à parte contrária", "media")
    # eproc: "Ato ordinatório ... O ato refere-se ao seguinte evento: Evento 188 - 04/12/2026 - APELAÇÃO"
    ev = re.search(r"refere-se aos? seguintes? eventos?:\s*(.{0,300})", s)
    if ev:
        e = ev.group(1)
        if re.search(r"\bapelacao\b", e):
            return r("Contrarrazões de Apelação", "a outra parte apelou (evento do eproc): prazo de contrarrazões", "alta")
        if re.search(r"recurso (?:especial|extraordinario)", e):
            return r("Contrarrazões a Recurso Especial/Extraordinário", "recurso da outra parte (evento do eproc)", "media")
        if re.search(r"embargos de declarac", e):
            return r("Contrarrazões a embargos de declaração", "embargos de declaração (evento do eproc)", "media")
        if re.search(r"conhecido o recurso|nao[- ]provido|provido|julgamento", e):
            return r("Recurso Especial", "acórdão de 2º grau: avaliar embargos de declaração (5 dias) ou REsp/RE (15 dias)", "media")
        if re.search(r"deposito|recolhimento|juntada|ato cumprido|expedi", e):
            return r("Ciência (sem prazo)", "ato de mero andamento (evento do eproc)", "media")
    if ("acordao" in doc or re.search(r"^\s*acordao\b", s)) and trib_sup:
        return r("Ciência (sem prazo)", "acórdão de tribunal superior: avaliar embargos ou recurso extraordinário", "baixa")
    if re.search(r"julgo extint[ao]|declaro extint[ao]|extingo (?:o|a) (?:processo|execucao|cumprimento)", s) and \
            re.search(r"art(?:igo)?\.?\s*924|pagamento|satisfeit|quitad", s):
        return r("Ciência (sem prazo)", "sentença de extinção pelo pagamento (art. 924, II): conferir alvará/levantamento", "media")
    if aud and re.search(r"(designo|designada|redesignada|redesigno|pauta|incluido em pauta|fica[m]? designad|audiencia (?:inicial|una|de instrucao|de conciliacao|telepresencial|de julgamento))", s):
        return r("Audiência", "o texto designa audiência", "alta")
    if re.search(r"pericia (?:designada|sera realizada|agendada)|comparecer[^.]{0,60}pericia", s) and aud:
        return r("Perícia (comparecimento)", "o texto marca perícia", "alta")
    if "quesito" in s:
        return r("Quesitos e assistente técnico", "o texto pede quesitos")
    if re.search(r"contrarraz|contra-?raz|contraminuta", s):
        if "revista" in s:
            return r("Contrarrazões ao Recurso de Revista", "intimação para contrarrazões ao RR")
        if "agravo de peticao" in s:
            return r("Contraminuta ao Agravo de Petição", "intimação para contraminuta")
        if "apelac" in s:
            return r("Contrarrazões de Apelação", "intimação para contrarrazões à apelação")
        if re.search(r"especial|extraordinario", s):
            return r("Contrarrazões a Recurso Especial/Extraordinário", "intimação para contrarrazões")
        if "embargos de declarac" in s:
            return r("Contrarrazões a embargos de declaração", "intimação sobre embargos de declaração")
        return r("Contrarrazões ao Recurso Ordinário" if trab else "Contrarrazões de Apelação",
                 "intimação para contrarrazões")
    if "acordao" in doc or re.search(r"\bacordao\b|acordam os (?:magistrados|desembargadores)", s):
        return r("Recurso de Revista" if trab else "Recurso Especial", "acórdão publicado: prazo recursal", "media")
    if "sentenca" in doc or re.search(r"julgo (?:totalmente |parcialmente )?(?:procedente|improcedente)|ante o exposto,? julgo|isto posto,? julgo", s):
        if re.search(r"homologo|homologado", s) and "acordo" in s:
            return r("Ciência (sem prazo)", "sentença homologatória de acordo", "media")
        return r("Recurso Ordinário" if trab else "Apelação", "sentença publicada: prazo recursal", "alta")
    if re.search(r"embargos a execucao|garantido o juizo|garantida a execucao", s) and trab:
        return r("Embargos à execução", "abertura de prazo para embargos à execução")
    if re.search(r"impugna[^.]{0,40}(?:calculos|sentenca de liquidacao)|art\.? 879", s) and trab:
        return r("Impugnação aos cálculos / sentença de liquidação", "liquidação: prazo para impugnar")
    if re.search(r"calculos|conta de liquidacao|planilha de calculo", s):
        return r("Manifestação sobre cálculos" if trab else "Manifestação", "o texto trata de cálculos")
    if re.search(r"art\.? 523|pagar o debito|efetue o pagamento|cumprimento voluntario", s) and not trab:
        return r("Pagamento / cumprimento voluntário", "intimação para pagamento (CPC 523)")
    if re.search(r"impugnacao ao cumprimento|art\.? 525", s):
        return r("Impugnação ao cumprimento de sentença", "prazo para impugnar o cumprimento")
    if re.search(r"deposit[ea]|recolh|pague|pagamento", s) and trab:
        return r("Depósito / pagamento (trabalhista)", "intimação para depósito/pagamento")
    if re.search(r"cite-se|citacao|para contestar|apresentar contestacao|oferecer contestacao", s) and not trab and polo != "autor":
        return r("Contestação", "citação/intimação para contestar")
    if re.search(r"replica|sobre a contestacao|manifestar-se sobre a defesa|impugnar a contestacao", s):
        return r("Réplica" if not trab else "Manifestação", "intimação para réplica/manifestação sobre a defesa")
    if re.search(r"especifi[cq][a-z]* (?:as )?provas|provas que pretende", s):
        return r("Especificação de provas", "intimação para especificar provas")
    if re.search(r"razoes finais|memoriais", s):
        return r("Razões finais", "prazo para razões finais")
    if re.search(r"manifest|diga|digam|falar sobre|ciencia|requerer o que entender", s):
        if not dias and re.search(r"\bciencia\b", s) and not re.search(r"manifest|diga", s):
            return r("Ciência (sem prazo)", "apenas ciência", "baixa")
        return r("Manifestação", "o texto pede manifestação", "media")
    if not dias and not re.search(r"para (?:que |o |a )?(?:junte|apresente|comprove|informe|indique|regularize|recolha|traga)|"
                                  r"no prazo|sob pena|querendo", s):
        return r("Ciência (sem prazo)", "não há ordem dirigida à parte: conferir", "baixa")
    return r("Manifestação", "não identifiquei o ato: conferir", "baixa")


# ------------------------------------------------------------------ formatação
def _texto_corpo(h):
    t = djen.texto_limpo(h)
    t = re.sub(r"\n\s*Intimado\(s\)\s*/\s*Citado\(s\)[\s\S]*$", "", t).strip()
    # o cabeçalho (tribunal, vara, partes, advogados) já aparece em campos próprios: começa no ato
    m = re.search(r"(?m)(INTIMA[ÇC][ÃA]O|NOTIFICA[ÇC][ÃA]O|DESPACHO/DECIS[ÃA]O|DESPACHO|DECIS[ÃA]O|SENTEN[ÇC]A|"
                  r"ATO ORDINAT[ÓO]RIO|AC[ÓO]RD[ÃA]O|EDITAL|CERTID[ÃA]O)\b", t[:2500])
    if m and m.start() > 40 and re.search(r"(RECLAMANTE|AUTOR|EXEQUENTE|REQUERENTE|RECORRENTE|AGRAVANTE|APELANTE)\s*:", t[:m.start()]):
        t = t[m.start():]
    t = re.sub(r"^(INTIMA[ÇC][ÃA]O)\s+(Fica)", r"\1\n\2", t)
    return t


def chave(item):
    """Mesma intimação enviada a várias partes vem repetida: junta pelo processo + conteúdo."""
    corpo = re.sub(r"\s+", " ", _texto_corpo(item.get("texto")))[:3000]
    base = f"{item.get('numero_processo')}|{item.get('data_disponibilizacao')}|{corpo}"
    return "djen-" + hashlib.sha1(base.encode("utf-8")).hexdigest()[:16]


def nosso_polo(partes):
    """'autor' ou 'reu', pelo lado em que o escritório aparece como advogado."""
    for p in partes or []:
        if isinstance(p, dict) and any(djen.MEU_OAB in re.sub(r"\D", "", a) for a in p.get("advogados") or []):
            lado = djen._polo(str(p.get("papel", "")).upper())
            if lado:
                return "autor" if lado == "ativo" else "reu"
    return None


def formatar(item, area=None, polo=None):
    numero = re.sub(r"\D", "", item.get("numero_processo") or "")
    trib = item.get("siglaTribunal") or ""
    area = area or ("trabalhista" if trib.startswith("TRT") or trib == "TST" else "civel")
    corpo = _texto_corpo(item.get("texto"))
    partes = djen.partes_com_advogados(item.get("texto"), [item])
    polo = polo or nosso_polo(partes)
    intimados = [d.get("nome") for d in item.get("destinatarios") or [] if d.get("nome")]
    disp = item.get("data_disponibilizacao")
    sug = sugerir(corpo, item.get("tipoDocumento"), area, polo)
    return {
        "id": chave(item),
        "djen_id": item.get("id"),
        "processo": numero,
        "numero_formatado": (f"{numero[:7]}-{numero[7:9]}.{numero[9:13]}.{numero[13]}.{numero[14:16]}.{numero[16:]}"
                             if len(numero) == 20 else item.get("numeroprocessocommascara") or numero),
        "tribunal": trib,
        "area": area,
        "orgao": item.get("nomeOrgao"),
        "classe": (item.get("nomeClasse") or "").capitalize(),
        "tipo_documento": item.get("tipoDocumento"),
        "tipo_comunicacao": item.get("tipoComunicacao"),
        "disponibilizacao": disp,
        "publicacao": data_publicacao(disp) if disp else None,
        "partes": partes,
        "intimados": intimados,
        "texto": corpo[:20000],
        "link": item.get("link"),
        "sugestao": sug,
        "fonte": "DJEN",
    }

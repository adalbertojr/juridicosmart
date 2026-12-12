"""Transforma a captura do TecnoJuris (pagina.txt) em uma lista estruturada de publicações.

Regra de ouro: NENHUMA publicação pode sumir. Cada bloco "Confirmar | Apagar" vira um item,
mesmo que o leitor não consiga extrair nada dele (fica marcado como 'REVISAR').

Uso: py ler_publicacoes.py [AAAA-MM-DD]   -> gera publicacoes.json na pasta do dia
"""
import sys, re, json
from datetime import date
import config

CNJ = re.compile(r"(\d{7})-?(\d{2})\.?(\d{4})\.?(\d)\.?(\d{2})\.?(\d{4})")

TRIBUNAIS = {  # (segmento J, TR) -> (tribunal, sistema)
    ("8", "21"): ("TJRS", "eproc"), ("8", "26"): ("TJSP", "esaj"), ("8", "24"): ("TJSC", "eproc"),
    ("8", "16"): ("TJPR", "projudi"), ("4", "04"): ("TRF4", "eproc"), ("5", "00"): ("TST", "pje"),
}

def tribunal(j, tr):
    if j == "5" and tr != "00":
        return f"TRT{int(tr)}", "pje"
    return TRIBUNAIS.get((j, tr), (f"J{j}.TR{tr}", "desconhecido"))

def campo(rotulo, texto):
    m = re.search(rf"^{rotulo}:\s*(.+)$", texto, re.M | re.I)
    return m.group(1).strip() if m else ""

def entre(ini, fim, texto):
    m = re.search(rf"{ini}:?\s*(.+?)\s+(?:{fim})", texto, re.S | re.I)
    return m.group(1).strip() if m else ""

SEPARADOR = re.compile(r"Confirmar\s*\|?\s*Apagar")  # o TecnoJuris já usou "Confirmar | Apagar" e "Confirmar Apagar"


def ler(texto):
    m0 = re.search(r"(?m)^(?:Diário:|Área:)", texto)
    inicio = m0.start() if m0 else texto.find("Área:")
    corpo = texto[inicio:] if inicio >= 0 else texto
    blocos = [b.strip() for b in SEPARADOR.split(corpo)]
    blocos = [b for b in blocos if "número:" in b or "Termo pesquisado" in b or CNJ.search(b)]
    pubs = []
    for i, b in enumerate(blocos, 1):
        # o número certo vem depois de "Processo:" (antes disso pode haver a barra lateral "Recentes" do site)
        mp = re.search(r"Processo:\s*" + CNJ.pattern, b)
        m = mp if mp else CNJ.search(b[b.find("número:"):] if "número:" in b else b)
        cnj = f"{m[1]}-{m[2]}.{m[3]}.{m[4]}.{m[5]}.{m[6]}" if m else ""
        trib, sistema = tribunal(m[4], m[5]) if m else ("", "")
        conteudo = entre("Conteúdo", r"\|comunicacao_id|$", b) or b.split("\n\n", 1)[-1]
        p = {
            "ordem": i,
            "numero_tecnojuris": campo("número", b),
            "area": campo("Área", b),
            "diario": campo("diário", b),
            "disponibilizacao": campo("disponibilização", b),
            "publicacao": campo("publicação", b),
            "processo": cnj,
            "tribunal": trib,
            "sistema": sistema,
            "grau_instancia": "2º grau" if re.search(r"\b(ROT|AP|AIRO|ROPS|Relator|Turma|Câmara|Desembargador)\b", b) else "",
            "orgao": entre("Órgão", "Data de disponibiliza|Tipo de comunica", b),
            "tipo": entre("Tipo de comunicação", "Meio", b),
            "classe": entre("Classe", "Conteúdo", b),
            "partes": re.findall(r"Parte:\s*(.+?)\s+Polo:\s*(\w+)", b),
            "inteiro_teor": (re.search(r"Inteiro teor:\s*(https?://\S+)", b) or [None, ""])[1],
            "comunicacao_id": (re.search(r"comunicacao_id:\s*(\d+)", b) or [None, ""])[1],
            "sigiloso": bool(re.search(r"sigilos", b, re.I)),
            "conteudo": conteudo.strip(),
            "texto_bruto": b,
        }
        p["status_leitura"] = "OK" if cnj and p["conteudo"] else "REVISAR"
        pubs.append(p)
    return pubs, len(SEPARADOR.findall(corpo))

if __name__ == "__main__":
    dia = sys.argv[1] if len(sys.argv) > 1 else date.today().isoformat()
    pasta = config.DADOS / "tecnojuris" / dia
    pubs, blocos_pagina = ler((pasta / "pagina.txt").read_text(encoding="utf-8"))
    (pasta / "publicacoes.json").write_text(json.dumps(pubs, ensure_ascii=False, indent=1), encoding="utf-8")
    alerta = "" if len(pubs) == blocos_pagina else f"  *** ATENÇÃO: página tem {blocos_pagina} blocos, lidos {len(pubs)} ***"
    print(f"{len(pubs)} publicação(ões) lidas{alerta}")
    for p in pubs:
        print(f" {p['ordem']:>2}. [{p['status_leitura']}] {p['processo'] or 'SEM NÚMERO'} | {p['tribunal']} {p['grau_instancia']} | "
              f"{p['orgao'][:45]} | disp. {p['disponibilizacao']}{' | SIGILOSO' if p['sigiloso'] else ''}")

"""JurídicoSmart — servidor web (Render) com banco Turso.

Variáveis de ambiente obrigatórias no Render:
  TURSO_URL, TURSO_TOKEN   banco
  APP_USUARIO, APP_SENHA   login da interface
  SECRET_KEY               chave das sessões (texto aleatório longo)
  ROBO_TOKEN               chave que o robô local usa para enviar intimações
Opcional: DATAJUD_API_KEY (se o CNJ trocar a chave pública).
"""
import base64
import hashlib
import hmac
import json
import os
import re
import secrets
from datetime import datetime, timedelta
from functools import wraps

from flask import Flask, jsonify, request, send_from_directory, session

import datajud
import db
import djen
import intimacoes as intim
import pedidos as ped
import prazos as calc

app = Flask(__name__, static_folder="static")
app.config.update(
    SECRET_KEY=os.environ.get("SECRET_KEY") or hashlib.sha256(
        ("js-sessao|" + os.environ.get("APP_SENHA", "") + os.environ.get("TURSO_TOKEN", "")).encode()).hexdigest()
    if os.environ.get("APP_SENHA") else secrets.token_hex(32),
    SESSION_COOKIE_HTTPONLY=True,
    SESSION_COOKIE_SAMESITE="Lax",
    SESSION_COOKIE_SECURE=os.environ.get("RENDER") is not None,
    PERMANENT_SESSION_LIFETIME=timedelta(days=90),
)

APP_USUARIO = os.environ.get("APP_USUARIO", "")
APP_SENHA = os.environ.get("APP_SENHA", "")
ROBO_TOKEN = os.environ.get("ROBO_TOKEN", "")


def agora():
    return datetime.now().isoformat(timespec="seconds")


def agora_us():  # precisão de microssegundos para a fila de captura
    return datetime.now().isoformat(timespec="microseconds")


def erro(msg, code=400):
    return jsonify({"erro": msg}), code


def _hash(t):
    return hashlib.sha256(t.encode()).hexdigest()


def _robo_ok():
    """O robô local se identifica com um token pareado (aprovado no site), ROBO_TOKEN ou usuário/senha."""
    tok = request.headers.get("X-Robo-Token", "")
    if ROBO_TOKEN and tok and hmac.compare_digest(tok, ROBO_TOKEN):
        return True
    if tok and db.one("SELECT 1 AS ok FROM robo_tokens WHERE token_hash = ? AND aprovado = 1", _hash(tok)):
        return True
    auth = request.authorization
    return bool(auth and APP_USUARIO and APP_SENHA and hmac.compare_digest(auth.username or "", APP_USUARIO)
                and hmac.compare_digest(auth.password or "", APP_SENHA))


def login_requerido(permite_robo=False):
    def deco(f):
        @wraps(f)
        def w(*a, **kw):
            if session.get("usuario") or (permite_robo and _robo_ok()):
                return f(*a, **kw)
            return erro("Faça login.", 401)
        return w
    return deco


# ---------------------------------------------------------------- autenticação
@app.route("/")
def index():
    return send_from_directory("static", "index.html")


@app.route("/api/status")
def status():
    return jsonify({"status": "ok", "versao": "7.0-piloto", "data": agora()})


@app.route("/api/login", methods=["POST"])
def login():
    d = request.json or {}
    if not APP_USUARIO or not APP_SENHA:
        return erro("Login não configurado no servidor (APP_USUARIO/APP_SENHA).", 500)
    ok = hmac.compare_digest(d.get("usuario", ""), APP_USUARIO) and \
        hmac.compare_digest(d.get("senha", ""), APP_SENHA)
    if not ok:
        return erro("Usuário ou senha incorretos.", 401)
    session.permanent = True
    session["usuario"] = APP_USUARIO
    return jsonify({"ok": True})


@app.route("/api/logout", methods=["POST"])
def logout():
    session.clear()
    return jsonify({"ok": True})


@app.route("/api/me")
def me():
    return jsonify({"usuario": session.get("usuario")})


# ---------------------------------------------------------------- pareamento do robô (sem senha)
@app.route("/api/robo/parear", methods=["POST"])
def robo_parear():
    """O robô pede acesso: recebe um token (ainda inválido) e um código para aprovar no site."""
    token = secrets.token_urlsafe(32)
    codigo = "".join(secrets.choice("ABCDEFGHJKLMNPQRSTUVWXYZ23456789") for _ in range(6))
    disp = ((request.json or {}).get("dispositivo") or "")[:60]
    db.q("INSERT INTO robo_tokens (token_hash, codigo, aprovado, dispositivo, criado_em) VALUES (?, ?, 0, ?, ?)",
         _hash(token), codigo, disp, agora())
    return jsonify({"token": token, "codigo": codigo,
                    "aprovar_em": request.host_url.rstrip("/") + "/parear?codigo=" + codigo})


VIGIA = {"visto": None}


@app.route("/api/robo/status")
def robo_status():
    ok = _robo_ok()
    if ok and request.args.get("vigia"):
        VIGIA["visto"] = agora()
    return jsonify({"aprovado": ok})


@app.route("/api/robo/vigia")
@login_requerido()
def robo_vigia():
    v = VIGIA["visto"]
    vivo = bool(v) and datetime.fromisoformat(v) > datetime.now() - timedelta(minutes=3)
    return jsonify({"vivo": vivo, "visto": v})


@app.route("/parear")
def pagina_parear():
    codigo = re.sub(r"[^A-Z0-9]", "", (request.args.get("codigo") or "").upper())[:6]
    if not codigo and session.get("usuario"):
        limite = (datetime.now() - timedelta(minutes=30)).isoformat(timespec="seconds")
        pend = db.q("SELECT codigo, dispositivo, criado_em FROM robo_tokens WHERE aprovado = 0 AND criado_em > ? "
                    "ORDER BY criado_em DESC", limite)
        itens = "".join(f"<li><a href='/parear?codigo={x['codigo']}'>{x['dispositivo'] or 'robô'} — código {x['codigo']} "
                        f"({x['criado_em'][11:16]})</a></li>" for x in pend) or "<li>Nenhum pedido pendente.</li>"
        return (f"<!DOCTYPE html><html lang='pt-BR'><meta charset='utf-8'><title>Parear</title><body style='font-family:system-ui;"
                f"max-width:520px;margin:12vh auto'><h2>Pedidos de autorização</h2><ul>{itens}</ul></body></html>")
    p = db.one("SELECT dispositivo, aprovado, criado_em FROM robo_tokens WHERE codigo = ? ORDER BY criado_em DESC",
               codigo) if codigo else None
    if not session.get("usuario"):
        corpo = "<p>Entre no JurídicoSmart primeiro e abra este link de novo.</p><p><a href='/'>Entrar</a></p>"
    elif not p:
        corpo = "<p>Código não encontrado.</p>"
    elif p["aprovado"]:
        corpo = f"<p>O robô <b>{p['dispositivo'] or ''}</b> já está autorizado.</p>"
    else:
        corpo = (f"<p>Autorizar o robô <b>{p['dispositivo'] or 'local'}</b> (código <b>{codigo}</b>, pedido em "
                 f"{p['criado_em'][:16].replace('T', ' ')}) a enviar dados ao JurídicoSmart?</p>"
                 f"<form method='post' action='/api/robo/aprovar'><input type='hidden' name='codigo' value='{codigo}'>"
                 f"<button id='aprovar' style='padding:10px 18px;background:#1d4e89;color:#fff;border:0;border-radius:6px'>"
                 f"Autorizar</button></form>")
    return (f"<!DOCTYPE html><html lang='pt-BR'><meta charset='utf-8'><title>Parear robô</title>"
            f"<body style='font-family:system-ui;max-width:520px;margin:12vh auto'><h2>JurídicoSmart · robô</h2>{corpo}</body></html>")


@app.route("/api/robo/aprovar", methods=["POST"])
@login_requerido()
def robo_aprovar():
    codigo = re.sub(r"[^A-Z0-9]", "", ((request.form.get("codigo") or (request.json or {}).get("codigo") if request.is_json
                                        else request.form.get("codigo")) or "").upper())[:6]
    db.q("UPDATE robo_tokens SET aprovado = 1 WHERE codigo = ? AND aprovado = 0 AND criado_em > ?",
         codigo, (datetime.now() - timedelta(minutes=30)).isoformat(timespec="seconds"))
    ok = db.one("SELECT 1 AS ok FROM robo_tokens WHERE codigo = ? AND aprovado = 1", codigo)
    if request.is_json:
        return jsonify({"ok": bool(ok)})
    return (f"<!DOCTYPE html><meta charset='utf-8'><body style='font-family:system-ui;max-width:520px;margin:12vh auto'>"
            f"<h2>{'Robô autorizado ✔' if ok else 'Código expirado ou inválido'}</h2></body>")


# ---------------------------------------------------------------- clientes
@app.route("/api/clientes")
@login_requerido()
def listar_clientes():
    return jsonify(db.q("SELECT * FROM clientes ORDER BY nome"))


def _cliente_id(nome):
    nome = (nome or "").strip()
    if not nome:
        return None
    c = db.one("SELECT id FROM clientes WHERE nome = ?", nome)
    if c:
        return c["id"]
    db.q("INSERT INTO clientes (nome, criado_em) VALUES (?, ?)", nome, agora())
    return db.one("SELECT id FROM clientes WHERE nome = ?", nome)["id"]


# ---------------------------------------------------------------- processos
CAMPOS_FICHA = ["tribunal", "sistema", "grau", "classe", "assuntos", "orgao", "data_ajuizamento",
                "ultima_movimentacao", "ultima_movimentacao_data"]
CAMPOS_DJEN = ["polo_ativo", "polo_passivo", "outros_participantes", "advogados"]
CAMPOS_EDITAVEIS = ["polo", "area", "parte_contraria", "valor_causa", "situacao", "observacoes",
                    "partes_curto", "estagio", "proximo_passo"] + CAMPOS_FICHA + CAMPOS_DJEN


def _gravar_ficha(pid, ficha):
    sets = ", ".join(f"{c} = ?" for c in CAMPOS_FICHA)
    stmts = [(f"UPDATE processos SET {sets}, datajud_atualizado_em = ?, atualizado_em = ? WHERE id = ?",
              [ficha.get(c) for c in CAMPOS_FICHA] + [agora(), agora(), pid])]
    for m in ficha["movimentos"]:
        stmts.append(("INSERT OR IGNORE INTO movimentos (processo_id, grau, data_hora, codigo, nome, complemento) "
                      "VALUES (?, ?, ?, ?, ?, ?)",
                      [pid, m["grau"], m["data_hora"], m["codigo"], m["nome"], m["complemento"]]))
    for i in range(0, len(stmts), 100):
        db.batch(stmts[i:i + 100])


@app.route("/api/processos")
@login_requerido()
def listar_processos():
    rows = db.q("""
        SELECT p.*, c.nome AS cliente,
          (SELECT MIN(prazo_interno) FROM prazos pz WHERE pz.processo_id = p.id AND pz.status = 'aberto') AS proximo_prazo,
          (SELECT SUM(valor) FROM pedidos pd WHERE pd.processo_id = p.id AND pd.risco IN ('provavel', 'possivel')) AS contingencia,
          (SELECT COUNT(*) FROM pedidos pd WHERE pd.processo_id = p.id) AS n_pedidos
        FROM processos p LEFT JOIN clientes c ON c.id = p.cliente_id
        ORDER BY c.nome, p.numero""")
    movs = {}
    for m in db.q("SELECT processo_id, nome, complemento FROM movimentos ORDER BY data_hora DESC"):
        movs.setdefault(m["processo_id"], []).append(m)
    for r in rows:
        r["numero_formatado"] = datajud.formatar(r["numero"])
        r["partes_auto"] = _partes_curto(r)
        est, prox = _estagio_auto(movs.get(r["id"], []), r.get("ultima_movimentacao"), r.get("polo"))
        r["estagio_auto"], r["proximo_passo_auto"] = est, prox
    return jsonify(rows)


# ------------------------------------------------ nome curto das partes e estágio do processo
_SUFIXOS = {"ltda", "ltda.", "s/a", "s.a.", "sa", "s.a", "epp", "me", "eireli", "cia", "cia.", "-", "&", "e",
            "de", "da", "do", "das", "dos"}
_EMPRESA = re.compile(r"\b(ltda|s/?a|s\.a\.|eireli|epp|me|cia|comercio|comércio|industria|indústria|servicos|serviços|"
                      r"participacoes|participações|empreendimentos|incorporacoes|incorporações|condominio|condomínio|"
                      r"associacao|associação|banco|construtora|grupo)\b", re.I)


_GENERICO = re.compile(r"^(ltda\.?|s/?a\.?|eireli|epp|me|cia\.?|com[eé]rcio|ind[uú]stria|servi[cç]os|participa[cç][oõ]es|"
                       r"administra[cç][aã]o|empreendimentos|incorpora[cç][oõ]es|construtora|grupo|banco|condom[ií]nio|"
                       r"associa[cç][aã]o|edif[ií]cio|laborat[oó]rios?|transportes?|distribuidora|importa[cç][aã]o|"
                       r"exporta[cç][aã]o|log[ií]stica|tecnologia|solu[cç][oõ]es|do|da|de|dos|das|e|&|-)$", re.I)


def _curto(nome):
    """'META CORREIAS & MAQUINAS LTDA' -> 'Meta'; 'JOÃO CARLOS DA SILVA' -> 'João Silva'."""
    if not nome:
        return ""
    nome = re.split(r"[,(]| - ", str(nome))[0].strip()
    pal = [w for w in nome.split() if w]
    if not pal:
        return ""
    cap = lambda w: w if any(c.islower() for c in w) else w.capitalize()
    if len(pal) <= 2:
        return " ".join(cap(w) for w in pal)
    if _EMPRESA.search(nome):
        while len(pal) > 1 and _GENERICO.match(pal[0]):  # 'Construtora Barbosa Mello' -> 'Barbosa Mello'
            pal = pal[1:]
        ini = []
        for w in pal:
            if w.lower() in _SUFIXOS or _GENERICO.match(w) or len(ini) == 2:
                break
            ini.append(w)
        return " ".join(cap(w) for w in (ini or pal[:1]))
    fim = [w for w in pal[1:] if w.lower() not in _SUFIXOS]
    return " ".join(cap(w) for w in [pal[0]] + fim[-1:])


def _partes_curto(r):
    if r.get("partes_curto"):
        return r["partes_curto"]
    cli = r.get("cliente") or (r.get("polo_passivo") if r.get("polo") == "reu" else r.get("polo_ativo"))
    contra = r.get("parte_contraria") or (r.get("polo_ativo") if r.get("polo") == "reu" else r.get("polo_passivo"))
    a, b = _curto(cli), _curto(contra)
    return f"{a} x {b}" if a and b else (a or b or "")


# (padrão na movimentação, estágio atual, próximo passo) — vale a primeira regra que casar, da mais recente para trás
_ESTAGIOS = [
    (r"arquivad|baixa definitiva", "Arquivado", "—"),
    (r"acordo", "Acordo homologado", "Acompanhar o pagamento das parcelas"),
    (r"alvar[aá]", "Alvará / levantamento de valores", "Aguardar o levantamento"),
    (r"extin[cç][aã]o da execu|extinta a execu|execu[cç][aã]o extinta|pagamento do d[eé]bito", "Execução extinta (pago)", "Arquivar"),
    (r"penhora|bloqueio|sisbajud|bacenjud|renajud|garantia do ju[ií]zo", "Execução: constrição de bens", "Aguardar embargos/impugnação ou levantamento"),
    (r"embargos [àa] execu|impugna[cç][aã]o .*c[aá]lculo|impugna[cç][aã]o ao cumprimento", "Execução: embargos/impugnação", "Aguardar decisão"),
    (r"homologa.*c[aá]lculo|homologa[cç][aã]o da liquida", "Cálculos homologados", "Pagar ou garantir a execução"),
    (r"liquida[cç]|c[aá]lculos?", "Em liquidação", "Aguardar homologação dos cálculos"),
    (r"cumprimento de senten|in[ií]cio da execu|execu[cç][aã]o", "Em execução", "Aguardar pagamento/garantia"),
    (r"tr[aâ]nsit", "Trânsito em julgado", "Liquidação / execução"),
    (r"recurso de revista|agravo de instrumento em recurso de revista|recurso especial|recurso extraordin", "Recurso a tribunal superior", "Aguardar admissibilidade/julgamento"),
    (r"provimento|n[aã]o[- ]provimento|ac[oó]rd[aã]o|julgamento do recurso", "Recurso julgado (2º grau)", "Avaliar recurso / aguardar trânsito"),
    (r"remetidos os autos|recurso ordin[aá]rio|apela[cç][aã]o|recurso inominado|agravo de peti", "Recurso interposto", "Aguardar julgamento do recurso"),
    (r"embargos de declara", "Embargos de declaração", "Aguardar decisão dos embargos"),
    (r"proced[eê]ncia em parte|procedente em parte", "Sentença: procedente em parte", "Avaliar recurso (prazo)"),
    (r"improced[eê]ncia|improcedente", "Sentença: improcedente", "Aguardar recurso da parte contrária"),
    (r"proced[eê]ncia|procedente", "Sentença: procedente", "Avaliar recurso (prazo)"),
    (r"senten[cç]a|julgad", "Sentença proferida", "Avaliar recurso (prazo)"),
    (r"conclus.*(julgamento|senten)", "Concluso para sentença", "Aguardar sentença"),
    (r"encerrad[ao] a instru|raz[oõ]es finais", "Instrução encerrada", "Aguardar sentença"),
    (r"per[ií]cia|laudo|perito", "Perícia", "Aguardar laudo / manifestar"),
    (r"audi[eê]ncia.*(realizada|conduzida)", "Audiência realizada", "Aguardar próxima fase"),
    (r"audi[eê]ncia.*(designada|redesignada|marcada)", "Audiência designada", "Aguardar audiência"),
    (r"contesta[cç]|defesa", "Defesa apresentada", "Aguardar instrução"),
    (r"cita[cç]|notifica[cç][aã]o inicial", "Citação", "Apresentar defesa"),
    (r"distribu", "Ação distribuída", "Aguardar citação/audiência"),
]


_AUTOR = {"Citação": "Aguardar a citação do réu", "Defesa apresentada": "Réplica / aguardar instrução",
          "Sentença: improcedente": "Avaliar recurso (prazo)", "Sentença: procedente": "Aguardar recurso da parte contrária"}


def _estagio_auto(movs, ultima=None, polo=None):
    textos = [f"{m.get('nome') or ''} {m.get('complemento') or ''}" for m in movs] or ([ultima] if ultima else [])
    for t in textos:
        for pad, est, prox in _ESTAGIOS:
            if re.search(pad, t, re.I):
                return est, (_AUTOR.get(est, prox) if polo == "autor" else prox)
    return (ultima or ""), ""


@app.route("/api/processos", methods=["POST"])
@login_requerido()
def criar_processo():
    d = request.json or {}
    try:
        n = datajud.limpar_numero(d.get("numero"))
        info = datajud.info_numero(n)
    except ValueError as e:
        return erro(str(e))
    if db.one("SELECT id FROM processos WHERE numero = ?", n):
        return erro("Esse processo já está cadastrado.")
    db.q("""INSERT INTO processos (numero, cliente_id, polo, area, tribunal, parte_contraria, valor_causa,
              observacoes, criado_em, atualizado_em) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
         n, _cliente_id(d.get("cliente")), d.get("polo"), d.get("area") or info["area"], info["tribunal"],
         d.get("parte_contraria"), _num(d.get("valor_causa")), d.get("observacoes"), agora(), agora())
    pid = db.one("SELECT id FROM processos WHERE numero = ?", n)["id"]
    db.q("UPDATE processos SET captura_solicitada_em = ? WHERE id = ?", agora_us(), pid)
    aviso = _atualizar_datajud(pid, n)
    return jsonify({"ok": True, "id": pid, "aviso": aviso})


@app.route("/api/captura", methods=["POST"])
@login_requerido()
def captura_lote():
    """Recebe vários números: cadastra os novos, pede ao robô a ficha completa de todos."""
    d = request.json or {}
    resultado = []
    for bruto in (d.get("numeros") or [])[:300]:
        try:
            n = datajud.limpar_numero(bruto)
            info = datajud.info_numero(n)
        except ValueError as e:
            resultado.append({"numero": bruto, "erro": str(e)})
            continue
        p = db.one("SELECT id FROM processos WHERE numero = ?", n)
        novo = not p
        if novo:
            db.q("INSERT INTO processos (numero, area, tribunal, cliente_id, criado_em, atualizado_em) VALUES (?, ?, ?, ?, ?, ?)",
                 n, info["area"], info["tribunal"], _cliente_id(d.get("cliente")), agora(), agora())
            p = db.one("SELECT id FROM processos WHERE numero = ?", n)
        db.q("UPDATE processos SET captura_solicitada_em = ? WHERE id = ?", agora_us(), p["id"])
        robo = n[13] == "8" and n[14:16] == "21" or n[13] == "5" and n[14:16] == "04"
        resultado.append({"numero": n, "numero_formatado": datajud.formatar(n), "id": p["id"], "novo": novo,
                          "robo": robo, "tribunal": info["tribunal"]})
    return jsonify({"itens": resultado})


def _num(v):
    if v in (None, ""):
        return None
    try:
        return float(str(v).replace(".", "").replace(",", ".")) if isinstance(v, str) else float(v)
    except ValueError:
        return None


def _atualizar_datajud(pid, n):
    """Monta a ficha juntando DataJud (andamento) e DJEN (partes, advogados, publicações)."""
    avisos = []
    # 1) DataJud
    try:
        res = datajud.consultar(n)
        if res["ficha"]:
            _gravar_ficha(pid, res["ficha"])
            if res["erros"]:
                avisos.append("DataJud parcial: " + "; ".join(res["erros"]))
        elif len(res["erros"]) == len(res["info"]["indices"]):
            avisos.append("O DataJud não respondeu agora (" + "; ".join(res["erros"]) + ").")
        else:
            avisos.append("Processo não está no DataJud (segredo de justiça ou ainda não indexado).")
        db.q("UPDATE processos SET datajud_atualizado_em = ? WHERE id = ?", agora(), pid)
    except Exception as e:
        avisos.append(f"Falha ao consultar o DataJud ({e}).")
    # 2) DJEN — por padrão vem do navegador (/djen); o servidor só tenta se configurado
    if os.environ.get("DJEN_NO_SERVIDOR") != "1":
        return " ".join(avisos) or None
    try:
        f = djen.consultar(n)
        if f:
            _gravar_djen(pid, f)
        else:
            avisos.append("Nenhuma publicação no DJEN para esse número.")
    except Exception as e:
        avisos.append(f"Falha ao consultar o DJEN ({e}).")
    return " ".join(avisos) or None


def _gravar_djen(pid, f):
    p = db.one("SELECT * FROM processos WHERE id = ?", pid)
    sets = {c: f.get(c) for c in CAMPOS_DJEN if f.get(c)}  # o Diário só acrescenta; nunca apaga o que o robô trouxe
    sets["djen_atualizado_em"] = agora()
    for c in ("orgao", "classe", "tribunal"):  # DJEN só completa o que o DataJud não trouxe
        if not p.get(c) and f.get(c):
            sets[c] = f[c]
    if f.get("valor_causa") and (p.get("valor_causa") is None or (p.get("valor_causa_fonte") or "").startswith("DJEN")):
        sets["valor_causa"], sets["valor_causa_fonte"] = f["valor_causa"], f["valor_causa_fonte"]
    if f.get("nosso_polo") and not p.get("polo"):
        sets["polo"] = "autor" if f["nosso_polo"] == "ativo" else "reu"
    polo = sets.get("polo") or p.get("polo")
    if not p.get("parte_contraria") and polo:
        contra = f.get("polo_passivo") if polo == "autor" else f.get("polo_ativo")
        if contra:
            sets["parte_contraria"] = re.sub(r"\s*\([^)]*\)$", "", contra.split(";")[0]).strip()
    if not p.get("cliente_id") and f.get("nosso_cliente"):
        sets["cliente_id"] = _cliente_id(f["nosso_cliente"])
    cols = list(sets)
    stmts = [(f"UPDATE processos SET {', '.join(c + ' = ?' for c in cols)}, atualizado_em = ? WHERE id = ?",
              [sets[c] for c in cols] + [agora(), pid])]
    for pub in f["publicacoes"]:
        stmts.append(("INSERT OR REPLACE INTO publicacoes (id, processo_id, data, tribunal, orgao, tipo, texto, link, "
                      "destinatarios) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                      [pub["id"], pid, pub["data"], pub["tribunal"], pub["orgao"], pub["tipo"], pub["texto"],
                       pub["link"], pub["destinatarios"]]))
    for i in range(0, len(stmts), 50):
        db.batch(stmts[i:i + 50])


@app.route("/api/processos/<int:pid>")
@login_requerido()
def ver_processo(pid):
    p = db.one("SELECT p.*, c.nome AS cliente FROM processos p LEFT JOIN clientes c ON c.id = p.cliente_id "
               "WHERE p.id = ?", pid)
    if not p:
        return erro("Processo não encontrado.", 404)
    p["numero_formatado"] = datajud.formatar(p["numero"])
    p["movimentos"] = db.q("SELECT * FROM movimentos WHERE processo_id = ? ORDER BY data_hora DESC LIMIT 200", pid)
    p["publicacoes"] = db.q("SELECT * FROM publicacoes WHERE processo_id = ? ORDER BY data DESC", pid)
    p["prazos"] = db.q("SELECT * FROM prazos WHERE processo_id = ? ORDER BY prazo_interno", pid)
    return jsonify(p)


@app.route("/api/processos/<int:pid>", methods=["PATCH"])
@login_requerido()
def editar_processo(pid):
    d = request.json or {}
    sets, args = [], []
    for c in CAMPOS_EDITAVEIS:
        if c in d:
            sets.append(f"{c} = ?")
            args.append(_num(d[c]) if c == "valor_causa" else (d[c] or None))
    if "valor_causa" in d:
        sets.append("valor_causa_fonte = ?")
        args.append("manual" if d["valor_causa"] not in (None, "") else None)
    if "cliente" in d:
        sets.append("cliente_id = ?")
        args.append(_cliente_id(d["cliente"]))
    if not sets:
        return erro("Nada para alterar.")
    db.q(f"UPDATE processos SET {', '.join(sets)}, atualizado_em = ? WHERE id = ?", *args, agora(), pid)
    return jsonify({"ok": True})


@app.route("/api/processos/<int:pid>/djen", methods=["POST"])
@login_requerido(permite_robo=True)
def receber_djen(pid):
    """O DJEN recusa o servidor (fora do Brasil); o navegador ou o robô consultam e mandam os itens brutos."""
    itens = (request.json or {}).get("itens") or []
    if not db.one("SELECT id FROM processos WHERE id = ?", pid):
        return erro("Processo não encontrado.", 404)
    f = djen.montar(itens)
    if not f:
        db.q("UPDATE processos SET djen_atualizado_em = ? WHERE id = ?", agora(), pid)
        return jsonify({"ok": True, "aviso": "Nenhuma publicação no DJEN para esse número."})
    _gravar_djen(pid, f)
    return jsonify({"ok": True, "publicacoes": len(f["publicacoes"])})


@app.route("/api/diag/datajud")
@login_requerido()
def diag_datajud():
    n = request.args.get("numero", "52811486220248210001")
    r = datajud.requests.post(f"{datajud.BASE}/api_publica_tjrs/_search",
                              headers={"Authorization": f"APIKey {datajud.DATAJUD_KEY}",
                                       "Content-Type": "application/json"},
                              json={"query": {"match": {"numeroProcesso": n}}}, timeout=30)
    return jsonify({"status": r.status_code, "corpo": r.text[:400], "chave_inicio": datajud.DATAJUD_KEY[:6]})


@app.route("/api/processos/<int:pid>/atualizar", methods=["POST"])
@login_requerido()
def atualizar_processo(pid):
    p = db.one("SELECT numero FROM processos WHERE id = ?", pid)
    if not p:
        return erro("Processo não encontrado.", 404)
    return jsonify({"ok": True, "aviso": _atualizar_datajud(pid, p["numero"])})


@app.route("/api/processos/<int:pid>", methods=["DELETE"])
@login_requerido()
def apagar_processo(pid):
    abertos = db.q("SELECT id, descricao, prazo_interno FROM prazos WHERE processo_id = ? AND status = 'aberto'", pid)
    if abertos and request.args.get("forcar") != "1":
        lista = "; ".join(f"{z.get('descricao') or 'prazo'} ({z.get('prazo_interno')})" for z in abertos)
        return erro(f"Este processo tem prazo(s) em aberto: {lista}. Baixe ou mova os prazos antes de excluir.", 409)
    db.batch([("DELETE FROM movimentos WHERE processo_id = ?", [pid]),
              ("DELETE FROM pedidos WHERE processo_id = ?", [pid]),
              ("DELETE FROM iniciais WHERE processo_id = ?", [pid]),
              ("DELETE FROM publicacoes WHERE processo_id = ?", [pid]),
              ("UPDATE prazos SET status = 'excluido' WHERE processo_id = ?", [pid]),
              ("INSERT INTO auditoria (quando, acao, alvo, detalhe) VALUES (?, ?, ?, ?)", [agora(), "excluir_processo", str(pid), ""]),
              ("DELETE FROM processos WHERE id = ?", [pid])])
    return jsonify({"ok": True})


# ---------------------------------------------------------------- robô local (dados que só existem logado)
@app.route("/api/robo/pendentes")
@login_requerido(permite_robo=True)
def robo_pendentes():
    """Processos cuja ficha ainda não tem valor da causa vindo do próprio sistema do tribunal."""
    if request.args.get("fila"):
        rows = db.q("""SELECT p.id, p.numero, p.tribunal, p.sistema, p.grau, p.area, p.polo, p.parte_contraria,
                         p.polo_ativo, p.polo_passivo, c.nome AS cliente,
                         CASE WHEN i.processo_id IS NULL THEN 1 ELSE 0 END AS precisa_inicial,
                         CASE WHEN p.copia_tipo IS NULL THEN 1 ELSE 0 END AS precisa_copia
                       FROM processos p LEFT JOIN iniciais i ON i.processo_id = p.id
                       LEFT JOIN clientes c ON c.id = p.cliente_id
                       WHERE p.captura_solicitada_em IS NOT NULL
                         AND (p.captura_concluida_em IS NULL OR p.captura_concluida_em < p.captura_solicitada_em)
                       ORDER BY p.captura_solicitada_em""")
        return jsonify(rows)
    rows = db.q("""SELECT p.id, p.numero, p.tribunal, p.sistema, p.grau FROM processos p
                   WHERE p.situacao = 'ativo' AND (p.valor_causa IS NULL OR p.valor_causa_fonte LIKE 'DJEN%'
                          OR p.ultima_movimentacao_data IS NULL OR p.ultima_movimentacao_data < date('now', '-1 day'))
                   ORDER BY p.id""")
    return jsonify(rows)


@app.route("/api/robo/complemento", methods=["POST"])
@login_requerido(permite_robo=True)
def robo_complemento():
    """O robô, logado no eproc/PJe, envia o que leu na capa do processo.
    JSON: {numero, valor_causa, sistema, polo_ativo, polo_passivo, advogados, fonte}"""
    d = request.json or {}
    try:
        n = datajud.limpar_numero(d.get("numero"))
    except ValueError as e:
        return erro(str(e))
    p = db.one("SELECT id, valor_causa_fonte, polo, parte_contraria FROM processos WHERE numero = ?", n)
    if not p:
        return erro("Processo não cadastrado.", 404)
    sets = {}
    if d.get("valor_causa") not in (None, "") and p.get("valor_causa_fonte") != "manual":
        sets["valor_causa"] = _num(d["valor_causa"])
        sets["valor_causa_fonte"] = d.get("fonte") or "robô"
    for c in ("polo_ativo", "polo_passivo", "advogados", "sistema", "grau", "classe", "assuntos", "orgao",
              "data_ajuizamento", "ultima_movimentacao", "ultima_movimentacao_data"):
        if d.get(c):
            sets[c] = d[c]
    sets["captura_concluida_em"] = agora_us()
    sets["captura_erro"] = (d.get("falha") or "")[:300] or None
    if not p.get("parte_contraria") and p.get("polo"):
        contra = d.get("polo_passivo") if p["polo"] == "autor" else d.get("polo_ativo")
        if contra:
            sets["parte_contraria"] = re.sub(r"\s*\([^)]*\)$", "", contra.split(";")[0]).strip()
    stmts = []
    if sets:
        cols = list(sets)
        stmts.append((f"UPDATE processos SET {', '.join(c + ' = ?' for c in cols)}, atualizado_em = ? WHERE id = ?",
                      [sets[c] for c in cols] + [agora(), p["id"]]))
    for m in (d.get("movimentos") or [])[:500]:
        stmts.append(("INSERT OR IGNORE INTO movimentos (processo_id, grau, data_hora, codigo, nome, complemento) "
                      "VALUES (?, ?, ?, ?, ?, ?)",
                      [p["id"], m.get("grau"), m.get("data_hora"), m.get("codigo"), m.get("nome"), m.get("complemento")]))
    for i in range(0, len(stmts), 100):
        db.batch(stmts[i:i + 100])
    return jsonify({"ok": True, "atualizados": list(sets), "movimentos": len(d.get("movimentos") or [])})


# ---------------------------------------------------------------- pedidos e risco
RISCOS = ("provavel", "possivel", "remoto")


def _gravar_pedidos_extraidos(pid, texto, fonte):
    r = ped.extrair(texto)
    db.q("INSERT OR REPLACE INTO iniciais (processo_id, texto, trecho_pedidos, fonte, valor_causa, baixado_em) "
         "VALUES (?, ?, ?, ?, ?, ?)", pid, texto[:400000], r["trecho"], fonte, r["valor_causa"], agora())
    # troca só os pedidos extraídos que ninguém editou; os manuais e os ajustados ficam
    stmts = [("DELETE FROM pedidos WHERE processo_id = ? AND origem = 'inicial' AND editado = 0", [pid])]
    ajustados = {x["ordem"] for x in db.q("SELECT ordem FROM pedidos WHERE processo_id = ? AND origem = 'inicial' "
                                           "AND editado = 1", pid)}
    for p in r["pedidos"]:
        if p["ordem"] in ajustados:
            continue
        stmts.append(("INSERT INTO pedidos (processo_id, ordem, descricao, valor, origem, criado_em, atualizado_em) "
                      "VALUES (?, ?, ?, ?, 'inicial', ?, ?)", [pid, p["ordem"], p["descricao"], p["valor"], agora(), agora()]))
    for i in range(0, len(stmts), 50):
        db.batch(stmts[i:i + 50])
    if r["valor_causa"]:
        db.q("UPDATE processos SET valor_causa = ?, valor_causa_fonte = 'petição inicial' "
             "WHERE id = ? AND (valor_causa IS NULL OR valor_causa_fonte LIKE 'DJEN%')", r["valor_causa"], pid)
    return r


@app.route("/api/processos/<int:pid>/pedidos")
@login_requerido()
def listar_pedidos(pid):
    lista = db.q("SELECT * FROM pedidos WHERE processo_id = ? ORDER BY ordem, id", pid)
    ini = db.one("SELECT fonte, valor_causa, baixado_em, trecho_pedidos FROM iniciais WHERE processo_id = ?", pid)
    p = db.one("SELECT inicial_solicitada_em FROM processos WHERE id = ?", pid) or {}
    tot = {"total": 0.0, "provavel": 0.0, "possivel": 0.0, "remoto": 0.0, "sem_risco": 0.0}
    for x in lista:
        v = x["valor"] or 0
        tot["total"] += v
        tot[x["risco"] if x["risco"] in RISCOS else "sem_risco"] += v
    tot = {k: round(v, 2) for k, v in tot.items()}
    return jsonify({"pedidos": lista, "inicial": ini, "totais": tot,
                    "aguardando_inicial": bool(p.get("inicial_solicitada_em")) and not ini})


@app.route("/api/processos/<int:pid>/pedidos", methods=["POST"])
@login_requerido()
def criar_pedido(pid):
    d = request.json or {}
    if not (d.get("descricao") or "").strip():
        return erro("Descreva o pedido.")
    ordem = (db.one("SELECT MAX(ordem) AS m FROM pedidos WHERE processo_id = ?", pid) or {}).get("m") or 0
    db.q("INSERT INTO pedidos (processo_id, ordem, descricao, valor, risco, observacao, origem, editado, criado_em, "
         "atualizado_em) VALUES (?, ?, ?, ?, ?, ?, 'manual', 1, ?, ?)", pid, ordem + 1, d["descricao"].strip(),
         _num(d.get("valor")), d.get("risco") if d.get("risco") in RISCOS else None, d.get("observacao"), agora(), agora())
    return jsonify({"ok": True})


@app.route("/api/pedidos/<int:zid>", methods=["PATCH"])
@login_requerido()
def editar_pedido(zid):
    d = request.json or {}
    sets, args = [], []
    for c in ("descricao", "valor", "risco", "observacao"):
        if c in d:
            v = d[c]
            if c == "valor":
                v = _num(v)
            if c == "risco":
                v = v if v in RISCOS else None
            sets.append(f"{c} = ?")
            args.append(v)
    if not sets:
        return erro("Nada para alterar.")
    db.q(f"UPDATE pedidos SET {', '.join(sets)}, editado = 1, atualizado_em = ? WHERE id = ?", *args, agora(), zid)
    return jsonify({"ok": True})


@app.route("/api/pedidos/<int:zid>", methods=["DELETE"])
@login_requerido()
def apagar_pedido(zid):
    db.q("DELETE FROM pedidos WHERE id = ?", zid)
    return jsonify({"ok": True})


@app.route("/api/processos/<int:pid>/pedidos/buscar", methods=["POST"])
@login_requerido()
def buscar_inicial(pid):
    """Pede ao robô a petição inicial (entra na fila de captura)."""
    db.q("UPDATE processos SET inicial_solicitada_em = ?, captura_solicitada_em = ? WHERE id = ?",
         agora_us(), agora_us(), pid)
    return jsonify({"ok": True})


@app.route("/api/processos/<int:pid>/pedidos/reextrair", methods=["POST"])
@login_requerido()
def reextrair(pid):
    ini = db.one("SELECT texto, fonte FROM iniciais WHERE processo_id = ?", pid)
    if not ini:
        return erro("A inicial ainda não foi baixada.")
    r = _gravar_pedidos_extraidos(pid, ini["texto"], ini["fonte"])
    return jsonify({"ok": True, "pedidos": len(r["pedidos"])})


@app.route("/api/robo/inicial", methods=["POST"])
@login_requerido(permite_robo=True)
def robo_inicial():
    d = request.json or {}
    try:
        n = datajud.limpar_numero(d.get("numero"))
    except ValueError as e:
        return erro(str(e))
    p = db.one("SELECT id FROM processos WHERE numero = ?", n)
    if not p:
        return erro("Processo não cadastrado.", 404)
    texto = d.get("texto") or ""
    if len(texto.strip()) < 200:
        return erro("Texto da inicial vazio ou curto demais.")
    r = _gravar_pedidos_extraidos(p["id"], texto, d.get("fonte") or "robô")
    db.q("UPDATE processos SET inicial_solicitada_em = NULL WHERE id = ?", p["id"])
    return jsonify({"ok": True, "pedidos": len(r["pedidos"]), "valor_causa": r["valor_causa"]})


# ---------------------------------------------------------------- prazos
def _tipo(tid):
    return db.one("SELECT * FROM tipos_ato WHERE id = ?", tid) if tid else None


def _validar_prazo(d):
    t = _tipo(d.get("tipo_id"))
    if d.get("tipo_id") and not t:
        raise ValueError("Tipo de ato não cadastrado.")
    if t:
        d["descricao"] = t["nome"]
        if t["audiencia"]:
            if not d.get("evento"):
                raise ValueError("Informe a data da audiência/perícia.")
            ev = d["evento"][:10]
            return 0, "uteis", {"vencimento": ev, "vencimento_portal": None, "prazo_interno": ev}
        if d.get("dias") in (None, ""):
            d["dias"] = t["dias"]
        d.setdefault("contagem", t["contagem"])
    if not d.get("descricao"):
        raise ValueError("Escolha o tipo de ato.")
    if not d.get("data_publicacao"):
        raise ValueError("Informe a data de publicação no Diário.")
    dias = int(d.get("dias") or 0)
    contagem = d.get("contagem") or "uteis"
    if contagem not in ("uteis", "corridos"):
        raise ValueError("Contagem inválida.")
    if dias == 0:  # ciência, sem prazo
        pub = d["data_publicacao"][:10]
        return 0, contagem, {"vencimento": pub, "vencimento_portal": None, "prazo_interno": pub}
    return dias, contagem, calc.calcular(d["data_publicacao"], dias, contagem, d.get("data_portal") or None)


def _inserir_prazo(d):
    dias, contagem, r = _validar_prazo(d)
    for campo, chave in (("vencimento_manual", "vencimento"), ("interno_manual", "prazo_interno")):
        if re.fullmatch(r"\d{4}-\d{2}-\d{2}", str(d.get(campo) or "")):
            r[chave] = d[campo]  # data ajustada à mão na tela
    t = _tipo(d.get("tipo_id"))
    db.q("""INSERT INTO prazos (processo_id, descricao, dias, contagem, data_publicacao, vencimento, data_portal,
              vencimento_portal, prazo_interno, intimacao_id, observacoes, tipo_id, instancia, hora, endereco,
              link_audiencia, evento, criado_em, atualizado_em)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
         d.get("processo_id") or None, d["descricao"], dias, contagem,
         (d.get("data_publicacao") or r["vencimento"])[:10], r["vencimento"], d.get("data_portal") or None,
         r["vencimento_portal"], r["prazo_interno"], d.get("intimacao_id"), d.get("observacoes"),
         t["id"] if t else None, t["instancia"] if t else None, d.get("hora") or None, d.get("endereco") or None,
         d.get("link_audiencia") or None, (d.get("evento") or "")[:10] or None, agora(), agora())
    zid = db.one("SELECT MAX(id) AS id FROM prazos")["id"]
    return zid, r


@app.route("/api/prazos/calcular", methods=["POST"])
@login_requerido()
def calcular_prazo():
    try:
        _, _, r = _validar_prazo({"descricao": "-", **(request.json or {})})
    except (ValueError, TypeError) as e:
        return erro(str(e))
    return jsonify(r)


@app.route("/api/prazos")
@login_requerido()
def listar_prazos():
    status = request.args.get("status", "aberto")
    sql = """SELECT pz.*, p.numero, p.area, p.orgao, p.polo_ativo, p.polo_passivo, p.parte_contraria,
             p.copia_tipo, p.copia_url, p.copia_em, p.sistema,
             c.nome AS cliente, t.audiencia AS eh_audiencia FROM prazos pz
             LEFT JOIN tipos_ato t ON t.id = pz.tipo_id
             LEFT JOIN processos p ON p.id = pz.processo_id LEFT JOIN clientes c ON c.id = p.cliente_id"""
    rows = db.q(sql + " WHERE pz.status = ? ORDER BY pz.prazo_interno", status) if status != "todos" \
        else db.q(sql + " WHERE pz.status != 'excluido' ORDER BY pz.prazo_interno DESC")
    ids = {r["intimacao_id"] for r in rows if r.get("intimacao_id")}
    intims = {}
    if ids:
        marcas = ",".join("?" * len(ids))
        for i in db.q(f"SELECT id, dados FROM intimacoes WHERE id IN ({marcas})", *ids):
            try:
                intims[i["id"]] = json.loads(i["dados"])
            except (TypeError, ValueError):
                pass
    for r in rows:
        r["numero_formatado"] = datajud.formatar(r.get("numero"))
        it = intims.get(r.get("intimacao_id"))
        if it:  # o que a agenda mostra: partes com advogados e o texto da intimação
            r["partes"] = it.get("partes") if isinstance(it.get("partes"), list) else []
            r["intimacao_texto"] = (it.get("texto") or "")[:6000]
            r["intimacao_link"] = it.get("link")
            r["intimacao_disp"] = it.get("disponibilizacao")
            r["orgao"] = r.get("orgao") or it.get("orgao")
    return jsonify(rows)


@app.route("/api/robo/copia", methods=["POST"])
@login_requerido(permite_robo=True)
def receber_copia():
    """O robô avisa onde guardou o PDF do processo (Drive compartilhado)."""
    d = request.json or {}
    numero = re.sub(r"\D", "", d.get("numero") or "")
    db.q("UPDATE processos SET copia_tipo = ?, copia_arquivo = ?, copia_url = COALESCE(?, copia_url), copia_em = ? WHERE numero = ?",
         d.get("tipo"), d.get("arquivo"), d.get("url"), agora(), numero)
    return jsonify({"ok": True})


@app.route("/api/prazos/<int:zid>/datas", methods=["PATCH"])
@login_requerido()
def reagendar_prazo(zid):
    """Reagenda: novo prazo interno/fatal (ou nova data e hora da audiência)."""
    d = request.json or {}
    ok = lambda v: bool(re.fullmatch(r"\d{4}-\d{2}-\d{2}", str(v or "")))
    z = db.one("SELECT * FROM prazos WHERE id = ?", zid)
    if not z:
        return erro("Prazo não encontrado.", 404)
    if d.get("evento"):
        if not ok(d["evento"]):
            return erro("Data inválida.")
        db.q("UPDATE prazos SET evento = ?, vencimento = ?, prazo_interno = ?, hora = COALESCE(?, hora), status = 'aberto', atualizado_em = ? WHERE id = ?",
             d["evento"], d["evento"], d["evento"], d.get("hora") or None, agora(), zid)
        return jsonify({"ok": True})
    venc, interno = d.get("vencimento"), d.get("prazo_interno")
    if not ok(venc) or not ok(interno):
        return erro("Informe o prazo interno e o prazo fatal.")
    if interno > venc:
        return erro("O prazo interno não pode ser depois do prazo fatal.")
    db.q("UPDATE prazos SET vencimento = ?, prazo_interno = ?, status = 'aberto', atualizado_em = ? WHERE id = ?",
         venc, interno, agora(), zid)
    return jsonify({"ok": True})


@app.route("/api/prazos/<int:zid>/notas", methods=["PATCH"])
@login_requerido(permite_robo=True)
def notas_prazo(zid):
    """Entendimento, providências e link da minuta (preenchidos por você ou pelo Claude)."""
    d = request.json or {}
    sets, args = [], []
    for c in ("resumo", "providencias", "peticao_url", "orientacao"):
        if c in d:
            sets.append(f"{c} = ?"); args.append((d[c] or "").strip() or None)
    if d.get("protocolo") in ("solicitado", "protocolado", "cancelado"):
        st = None if d["protocolo"] == "cancelado" else d["protocolo"]
        sets += ["protocolo_status = ?", "protocolo_em = ?"]; args += [st, agora() if st else None]
    if not sets:
        return erro("Nada para gravar.")
    db.q(f"UPDATE prazos SET {', '.join(sets)}, atualizado_em = ? WHERE id = ?", *args, agora(), zid)
    return jsonify({"ok": True})


@app.route("/api/prazos", methods=["POST"])
@login_requerido()
def criar_prazo():
    d = request.json or {}
    try:
        zid, r = _inserir_prazo(d)
    except (ValueError, TypeError) as e:
        return erro(str(e))
    if d.get("intimacao_id"):
        db.q("UPDATE intimacoes SET status = 'confirmada', prazo_id = ? WHERE id = ?", zid, d["intimacao_id"])
    return jsonify({"ok": True, "id": zid, **r})


@app.route("/api/prazos/<int:zid>", methods=["PATCH"])
@login_requerido()
def editar_prazo(zid):
    d = request.json or {}
    if set(d) == {"status"}:
        if d.get("status") not in ("aberto", "cumprido", "descartado"):
            return erro("Status inválido.")
        db.q("UPDATE prazos SET status = ?, atualizado_em = ? WHERE id = ?", d["status"], agora(), zid)
        return jsonify({"ok": True})
    if not db.one("SELECT id FROM prazos WHERE id = ?", zid):
        return erro("Prazo não encontrado.", 404)
    try:  # edição completa: mesmas regras do cadastro
        dias, contagem, r = _validar_prazo(d)
    except (ValueError, TypeError) as e:
        return erro(str(e))
    for campo, chave in (("vencimento_manual", "vencimento"), ("interno_manual", "prazo_interno")):
        if re.fullmatch(r"\d{4}-\d{2}-\d{2}", str(d.get(campo) or "")):
            r[chave] = d[campo]
    t = _tipo(d.get("tipo_id"))
    db.q("""UPDATE prazos SET processo_id = ?, descricao = ?, dias = ?, contagem = ?, data_publicacao = ?, vencimento = ?,
              data_portal = ?, vencimento_portal = ?, prazo_interno = ?, observacoes = ?, tipo_id = ?, instancia = ?,
              hora = ?, endereco = ?, link_audiencia = ?, evento = ?, atualizado_em = ? WHERE id = ?""",
         d.get("processo_id") or None, d["descricao"], dias, contagem, (d.get("data_publicacao") or r["vencimento"])[:10],
         r["vencimento"], d.get("data_portal") or None, r["vencimento_portal"], r["prazo_interno"], d.get("observacoes"),
         t["id"] if t else None, t["instancia"] if t else None, d.get("hora") or None, d.get("endereco") or None,
         d.get("link_audiencia") or None, (d.get("evento") or "")[:10] or None, agora(), zid)
    return jsonify({"ok": True, "id": zid, **r})


@app.route("/api/prazos/<int:zid>", methods=["DELETE"])
@login_requerido()
def apagar_prazo(zid):
    """Exclusão lógica: o prazo some da agenda, mas fica guardado (status 'excluido') e registrado no log."""
    z = db.one("SELECT id, processo_id, descricao, prazo_interno, status FROM prazos WHERE id = ?", zid)
    if not z:
        return erro("Prazo não encontrado.", 404)
    db.batch([("UPDATE prazos SET status = 'excluido', atualizado_em = ? WHERE id = ?", [agora(), zid]),
              ("INSERT INTO auditoria (quando, acao, alvo, detalhe) VALUES (?, ?, ?, ?)",
               [agora(), "excluir_prazo", str(zid), json.dumps({**z, "origem": request.headers.get("Referer")},
                                                                ensure_ascii=False)])])
    return jsonify({"ok": True})


@app.route("/api/prazos/<int:zid>/restaurar", methods=["POST"])
@login_requerido()
def restaurar_prazo(zid):
    db.q("UPDATE prazos SET status = 'aberto', atualizado_em = ? WHERE id = ? AND status = 'excluido'", agora(), zid)
    return jsonify({"ok": True})


@app.route("/api/auditoria")
@login_requerido()
def ver_auditoria():
    return jsonify(db.q("SELECT * FROM auditoria ORDER BY quando DESC LIMIT 200"))


# ---------------------------------------------------------------- configuração
CONFIG_PADRAO = {"captura_desde": "2026-12-10"}


def config(chave):
    row = db.one("SELECT valor FROM config WHERE chave = ?", chave)
    return row["valor"] if row else CONFIG_PADRAO.get(chave)


@app.route("/api/config")
@login_requerido()
def ler_config():
    return jsonify({k: config(k) for k in CONFIG_PADRAO})


@app.route("/api/config", methods=["POST"])
@login_requerido()
def gravar_config():
    d = request.json or {}
    for k in CONFIG_PADRAO:
        if k in d:
            db.q("INSERT OR REPLACE INTO config (chave, valor) VALUES (?, ?)", k, str(d[k]))
    return jsonify({k: config(k) for k in CONFIG_PADRAO})


# ---------------------------------------------------------------- tipos de ato
@app.route("/api/tipos")
@login_requerido()
def listar_tipos():
    return jsonify(db.q("SELECT * FROM tipos_ato WHERE ativo = 1 ORDER BY nome"))


@app.route("/api/tipos", methods=["POST"])
@login_requerido()
def criar_tipo():
    d = request.json or {}
    nome = re.sub(r"\s+", " ", (d.get("nome") or "")).strip()
    if len(nome) < 3:
        return erro("Dê um nome ao tipo de ato.")
    if db.one("SELECT id FROM tipos_ato WHERE lower(nome) = lower(?)", nome):
        return erro("Esse tipo já existe.")
    inst = d.get("instancia")
    db.q("INSERT INTO tipos_ato (nome, dias, contagem, area, instancia, audiencia, criado_em) VALUES (?, ?, ?, ?, ?, ?, ?)",
         nome, int(d.get("dias") or 0), d.get("contagem") or "uteis", d.get("area") or "ambas",
         int(inst) if str(inst or "") in ("2", "3") else None, 1 if d.get("audiencia") else 0, agora())
    return jsonify(db.one("SELECT * FROM tipos_ato WHERE nome = ?", nome))


# ---------------------------------------------------------------- intimações (Diário Nacional)
def _caches_sugestao():
    """Tudo o que a sugestão consulta, lido de uma vez (cada consulta ao banco custa uma ida à internet)."""
    return {"tipos": {t["nome"]: t for t in db.q("SELECT id, nome, dias FROM tipos_ato")},
            "orgaos": {o["nome"]: o["endereco"] for o in db.q("SELECT nome, endereco FROM orgaos")},
            "polos": {p["numero"]: p["polo"] for p in db.q("SELECT numero, polo FROM processos")}}


def _sugestao(item, cache=None):
    cache = cache or _caches_sugestao()
    numero = re.sub(r"\D", "", str(item.get("processo") or ""))
    polo = cache["polos"].get(numero) or intim.nosso_polo(item.get("partes") if isinstance(item.get("partes"), list) else [])
    sug = intim.sugerir(item["texto"], item.get("tipo_documento"), item.get("area"), polo)
    t = cache["tipos"].get(sug["tipo"])
    sug["tipo_id"] = (t or {}).get("id")
    sug["dias"] = sug["dias_texto"] if sug["dias_texto"] is not None else (t or {}).get("dias")
    if not sug.get("endereco") and item.get("orgao"):
        sug["endereco"] = cache["orgaos"].get(item["orgao"])
    return sug


def _silenciados():
    return {r["numero"] for r in db.q("SELECT numero FROM silenciados")}


def _salvar_intimacoes_djen(itens):
    tipos = {t["nome"]: t for t in db.q("SELECT * FROM tipos_ato")}
    mudos = _silenciados()
    existentes = set()
    novas = 0
    for raw in itens:
        try:
            numero = re.sub(r"\D", "", raw.get("numero_processo") or "")
            proc = db.one("SELECT id, area, polo FROM processos WHERE numero = ?", numero) if numero else None
            f = intim.formatar(raw, area=(proc or {}).get("area"), polo=(proc or {}).get("polo"))
        except Exception:
            continue
        if (f.get("disponibilizacao") or "") < (config("captura_desde") or ""):
            continue
        if raw.get("id"):
            db.q("INSERT OR IGNORE INTO djen_ids (comunicacao_id, intimacao_id, processo, disponibilizacao) VALUES (?, ?, ?, ?)",
                 str(raw["id"]), f["id"], f["processo"], f["disponibilizacao"])
        velha = db.one("SELECT dados FROM intimacoes WHERE id = ?", f["id"])
        if velha:  # mesma intimação dirigida a outra parte: junta partes e advogados
            existentes.add(f["id"])
            try:
                v = json.loads(velha["dados"])
                if isinstance(v.get("partes"), list):
                    novas_p = djen.mesclar_partes(v["partes"], f["partes"])
                    if novas_p != v["partes"]:
                        v["partes"] = novas_p
                        db.q("UPDATE intimacoes SET dados = ? WHERE id = ?", json.dumps(v, ensure_ascii=False), f["id"])
            except (TypeError, ValueError):
                pass
            continue
        existentes.add(f["id"])
        t = tipos.get(f["sugestao"]["tipo"])
        f["sugestao"]["tipo_id"] = t["id"] if t else None
        f["sugestao"]["dias"] = f["sugestao"]["dias_texto"] if f["sugestao"]["dias_texto"] is not None else (t or {}).get("dias")
        if not f["sugestao"].get("endereco") and f.get("orgao"):
            o = db.one("SELECT endereco FROM orgaos WHERE nome = ?", f["orgao"])
            f["sugestao"]["endereco"] = (o or {}).get("endereco")
        f["processo_id"] = (proc or {}).get("id")
        db.q("INSERT OR IGNORE INTO intimacoes (id, dados, status, criado_em, processo, disponibilizacao) "
             "VALUES (?, ?, ?, ?, ?, ?)", f["id"], json.dumps(f, ensure_ascii=False),
             "silenciada" if f["processo"] in mudos else "pendente", agora(), f["processo"], f["disponibilizacao"])
        novas += 1
    return novas


@app.route("/api/djen/intimacoes", methods=["POST"])
@login_requerido(permite_robo=True)
def receber_intimacoes_djen():
    """O navegador (ou o robô) consulta o Diário pela OAB e manda os itens brutos."""
    itens = (request.json or {}).get("itens") or []
    novas = _salvar_intimacoes_djen(itens)
    return jsonify({"ok": True, "recebidas": len(itens), "novas": novas})


@app.route("/api/intimacoes")
@login_requerido()
def listar_intimacoes():
    status = request.args.get("status", "pendente")
    desde = config("captura_desde")
    rows = db.q("SELECT id, dados, status, prazo_id FROM intimacoes WHERE status = ? AND (disponibilizacao >= ? OR id LIKE 'tj-%') "
                "ORDER BY disponibilizacao DESC, criado_em DESC", status, desde) if status != "todas" else db.q("SELECT id, dados, status, prazo_id FROM intimacoes "
                                                        "WHERE status != 'apagada' ORDER BY disponibilizacao DESC, criado_em DESC LIMIT 300")
    procs = {p["numero"]: p for p in db.q("SELECT p.id, p.numero, p.polo, c.nome AS cliente FROM processos p "
                                          "LEFT JOIN clientes c ON c.id = p.cliente_id")}
    out = []
    cache = _caches_sugestao() if status == "pendente" else None
    for row in rows:
        try:
            item = json.loads(row["dados"])
        except (TypeError, ValueError):
            item = {}
        item["id"] = row["id"]
        item["status"] = row["status"]
        item["prazo_id"] = row["prazo_id"]
        if row["status"] == "pendente" and item.get("sugestao") and item.get("texto"):
            item["sugestao"] = _sugestao(item, cache)  # regras sempre atualizadas
        p = procs.get(re.sub(r"\D", "", str(item.get("processo") or "")))
        item["processo_id"] = (p or {}).get("id")
        item["cliente"] = (p or {}).get("cliente")
        out.append(item)
    return jsonify(out)


@app.route("/api/intimacoes", methods=["POST"])
@login_requerido(permite_robo=True)
def salvar_intimacao():
    """Compatibilidade com o robô antigo (formato próprio)."""
    d = request.json or {}
    if not d.get("id"):
        return erro("Intimação sem id.")
    db.q("INSERT OR IGNORE INTO intimacoes (id, dados, status, criado_em, processo, disponibilizacao) VALUES (?, ?, ?, ?, ?, ?)",
         str(d["id"]), json.dumps(d, ensure_ascii=False), d.get("status", "pendente"), agora(),
         re.sub(r"\D", "", str(d.get("processo") or "")), d.get("publicacao"))
    return jsonify({"ok": True})


def _nosso_cliente(item):
    """Parte(s) que o escritório representa na publicação (advogado com a nossa OAB)."""
    nomes = [p["nome"] for p in item.get("partes") or [] if isinstance(p, dict)
             and any(djen.MEU_OAB in re.sub(r"\D", "", a) for a in p.get("advogados") or [])]
    return nomes[0] if nomes else None


def _ficha_da_intimacao(item, cliente=None, polo=None):
    """Cadastra (ou completa) o processo da intimação; o robô entra na fila para a ficha completa.
    Sem cliente/polo informados, usa a parte em que o escritório aparece como advogado."""
    auto_cli, auto_polo = not cliente, not polo
    if auto_cli:
        cliente = _nosso_cliente(item)
    if auto_polo:
        polo = intim.nosso_polo(item.get("partes") if isinstance(item.get("partes"), list) else [])
    numero = re.sub(r"\D", "", str(item.get("processo") or ""))
    if len(numero) != 20:
        return None
    p = db.one("SELECT id, cliente_id, polo FROM processos WHERE numero = ?", numero)
    if not p:
        info = datajud.info_numero(numero)
        db.q("INSERT INTO processos (numero, area, tribunal, orgao, classe, criado_em, atualizado_em, captura_solicitada_em) "
             "VALUES (?, ?, ?, ?, ?, ?, ?, ?)", numero, info["area"], info["tribunal"], item.get("orgao"),
             item.get("classe"), agora(), agora(), agora_us())
        p = db.one("SELECT id, cliente_id, polo FROM processos WHERE numero = ?", numero)
    sets, args = [], []
    if auto_cli and p.get("cliente_id"):
        cliente = None  # não troca o cliente já cadastrado
    if auto_polo and p.get("polo"):
        polo = None
    if cliente:
        sets.append("cliente_id = ?"); args.append(_cliente_id(cliente))
    if polo in ("autor", "reu"):
        sets.append("polo = ?"); args.append(polo)
        contra = [x["nome"] for x in item.get("partes") or []
                  if djen._polo(str(x.get("papel", "")).upper()) == ("passivo" if polo == "autor" else "ativo")]
        if contra:
            sets.append("parte_contraria = COALESCE(parte_contraria, ?)"); args.append(contra[0])
    if sets:
        db.q(f"UPDATE processos SET {', '.join(sets)}, atualizado_em = ? WHERE id = ?", *args, agora(), p["id"])
    return p["id"]


@app.route("/api/intimacoes/<iid>/ficha", methods=["POST"])
@login_requerido()
def ficha_da_intimacao(iid):
    d = request.json or {}
    row = db.one("SELECT dados FROM intimacoes WHERE id = ?", iid)
    if not row:
        return erro("Intimação não encontrada.", 404)
    item = json.loads(row["dados"])
    pid = _ficha_da_intimacao(item, d.get("cliente"), d.get("polo"))
    if not pid:
        return erro("A intimação não traz um número de processo válido.")
    return jsonify({"ok": True, "processo_id": pid, "numero": re.sub(r"\D", "", item.get("processo") or "")})


@app.route("/api/intimacoes/<iid>/confirmar", methods=["POST"])
@login_requerido()
def confirmar_intimacao(iid):
    """Confirma o tratamento: cadastra o processo (se preciso) e cria o prazo/audiência."""
    d = request.json or {}
    row = db.one("SELECT dados, status FROM intimacoes WHERE id = ?", iid)
    if not row:
        return erro("Intimação não encontrada.", 404)
    item = json.loads(row["dados"])
    pid = _ficha_da_intimacao(item, d.get("cliente"), d.get("polo"))
    if d.get("endereco") and item.get("orgao"):
        db.q("INSERT OR REPLACE INTO orgaos (nome, endereco, atualizado_em) VALUES (?, ?, ?)",
             item["orgao"], d["endereco"], agora())
    dados = {**d, "processo_id": pid, "intimacao_id": iid,
             "data_publicacao": d.get("data_publicacao") or item.get("publicacao")}
    extras = [e for e in (d.get("extras") or []) if isinstance(e, dict)]
    try:  # valida tudo antes de gravar qualquer prazo
        _validar_prazo(dict(dados))
        for e in extras:
            _validar_prazo({**e, "data_publicacao": e.get("data_publicacao") or dados["data_publicacao"]})
        zid, r = _inserir_prazo(dados)
        ids_extras = []
        for e in extras:
            zx, rx = _inserir_prazo({**e, "processo_id": pid, "intimacao_id": iid,
                                     "data_publicacao": e.get("data_publicacao") or dados["data_publicacao"]})
            ids_extras.append({"prazo_id": zx, **rx})
    except (ValueError, TypeError) as e:
        return erro(str(e))
    db.q("UPDATE intimacoes SET status = 'confirmada', prazo_id = ? WHERE id = ?", zid, iid)
    return jsonify({"ok": True, "prazo_id": zid, "processo_id": pid, "extras": ids_extras, **r})


@app.route("/api/intimacoes/<iid>/status", methods=["PATCH"])
@login_requerido()
def status_intimacao(iid):
    st = (request.json or {}).get("status", "pendente")
    if st not in ("pendente", "descartada", "confirmada", "apagada", "silenciada"):
        return erro("Status inválido.")
    db.q("UPDATE intimacoes SET status = ? WHERE id = ?", st, iid)
    return jsonify({"ok": True})


@app.route("/api/intimacoes/<iid>/silenciar", methods=["POST"])
@login_requerido()
def silenciar_processo(iid):
    """Não receber mais intimações deste processo (as que chegarem ficam guardadas como 'silenciada')."""
    row = db.one("SELECT processo FROM intimacoes WHERE id = ?", iid)
    numero = re.sub(r"\D", "", (row or {}).get("processo") or "")
    if len(numero) != 20:
        return erro("Intimação sem número de processo.")
    db.q("INSERT OR REPLACE INTO silenciados (numero, criado_em, motivo) VALUES (?, ?, ?)", numero, agora(),
         (request.json or {}).get("motivo"))
    db.q("UPDATE intimacoes SET status = 'silenciada' WHERE processo = ? AND status = 'pendente'", numero)
    return jsonify({"ok": True, "numero": numero})


@app.route("/api/silenciados")
@login_requerido()
def listar_silenciados():
    rows = db.q("SELECT * FROM silenciados ORDER BY criado_em DESC")
    movs = {}
    for m in db.q("SELECT processo_id, nome, complemento FROM movimentos ORDER BY data_hora DESC"):
        movs.setdefault(m["processo_id"], []).append(m)
    for r in rows:
        r["numero_formatado"] = datajud.formatar(r["numero"])
        r["partes_auto"] = _partes_curto(r)
        est, prox = _estagio_auto(movs.get(r["id"], []), r.get("ultima_movimentacao"), r.get("polo"))
        r["estagio_auto"], r["proximo_passo_auto"] = est, prox
    return jsonify(rows)


# ------------------------------------------------ nome curto das partes e estágio do processo
_SUFIXOS = {"ltda", "ltda.", "s/a", "s.a.", "sa", "s.a", "epp", "me", "eireli", "cia", "cia.", "-", "&", "e",
            "de", "da", "do", "das", "dos"}
_EMPRESA = re.compile(r"\b(ltda|s/?a|s\.a\.|eireli|epp|me|cia|comercio|comércio|industria|indústria|servicos|serviços|"
                      r"participacoes|participações|empreendimentos|incorporacoes|incorporações|condominio|condomínio|"
                      r"associacao|associação|banco|construtora|grupo)\b", re.I)


_GENERICO = re.compile(r"^(ltda\.?|s/?a\.?|eireli|epp|me|cia\.?|com[eé]rcio|ind[uú]stria|servi[cç]os|participa[cç][oõ]es|"
                       r"administra[cç][aã]o|empreendimentos|incorpora[cç][oõ]es|construtora|grupo|banco|condom[ií]nio|"
                       r"associa[cç][aã]o|edif[ií]cio|laborat[oó]rios?|transportes?|distribuidora|importa[cç][aã]o|"
                       r"exporta[cç][aã]o|log[ií]stica|tecnologia|solu[cç][oõ]es|do|da|de|dos|das|e|&|-)$", re.I)


def _curto(nome):
    """'META CORREIAS & MAQUINAS LTDA' -> 'Meta'; 'JOÃO CARLOS DA SILVA' -> 'João Silva'."""
    if not nome:
        return ""
    nome = re.split(r"[,(]| - ", str(nome))[0].strip()
    pal = [w for w in nome.split() if w]
    if not pal:
        return ""
    cap = lambda w: w if any(c.islower() for c in w) else w.capitalize()
    if len(pal) <= 2:
        return " ".join(cap(w) for w in pal)
    if _EMPRESA.search(nome):
        while len(pal) > 1 and _GENERICO.match(pal[0]):  # 'Construtora Barbosa Mello' -> 'Barbosa Mello'
            pal = pal[1:]
        ini = []
        for w in pal:
            if w.lower() in _SUFIXOS or _GENERICO.match(w) or len(ini) == 2:
                break
            ini.append(w)
        return " ".join(cap(w) for w in (ini or pal[:1]))
    fim = [w for w in pal[1:] if w.lower() not in _SUFIXOS]
    return " ".join(cap(w) for w in [pal[0]] + fim[-1:])


def _partes_curto(r):
    if r.get("partes_curto"):
        return r["partes_curto"]
    cli = r.get("cliente") or (r.get("polo_passivo") if r.get("polo") == "reu" else r.get("polo_ativo"))
    contra = r.get("parte_contraria") or (r.get("polo_ativo") if r.get("polo") == "reu" else r.get("polo_passivo"))
    a, b = _curto(cli), _curto(contra)
    return f"{a} x {b}" if a and b else (a or b or "")


# (padrão na movimentação, estágio atual, próximo passo) — vale a primeira regra que casar, da mais recente para trás
_ESTAGIOS = [
    (r"arquivad|baixa definitiva", "Arquivado", "—"),
    (r"acordo", "Acordo homologado", "Acompanhar o pagamento das parcelas"),
    (r"alvar[aá]", "Alvará / levantamento de valores", "Aguardar o levantamento"),
    (r"extin[cç][aã]o da execu|extinta a execu|execu[cç][aã]o extinta|pagamento do d[eé]bito", "Execução extinta (pago)", "Arquivar"),
    (r"penhora|bloqueio|sisbajud|bacenjud|renajud|garantia do ju[ií]zo", "Execução: constrição de bens", "Aguardar embargos/impugnação ou levantamento"),
    (r"embargos [àa] execu|impugna[cç][aã]o .*c[aá]lculo|impugna[cç][aã]o ao cumprimento", "Execução: embargos/impugnação", "Aguardar decisão"),
    (r"homologa.*c[aá]lculo|homologa[cç][aã]o da liquida", "Cálculos homologados", "Pagar ou garantir a execução"),
    (r"liquida[cç]|c[aá]lculos?", "Em liquidação", "Aguardar homologação dos cálculos"),
    (r"cumprimento de senten|in[ií]cio da execu|execu[cç][aã]o", "Em execução", "Aguardar pagamento/garantia"),
    (r"tr[aâ]nsit", "Trânsito em julgado", "Liquidação / execução"),
    (r"recurso de revista|agravo de instrumento em recurso de revista|recurso especial|recurso extraordin", "Recurso a tribunal superior", "Aguardar admissibilidade/julgamento"),
    (r"provimento|n[aã]o[- ]provimento|ac[oó]rd[aã]o|julgamento do recurso", "Recurso julgado (2º grau)", "Avaliar recurso / aguardar trânsito"),
    (r"remetidos os autos|recurso ordin[aá]rio|apela[cç][aã]o|recurso inominado|agravo de peti", "Recurso interposto", "Aguardar julgamento do recurso"),
    (r"embargos de declara", "Embargos de declaração", "Aguardar decisão dos embargos"),
    (r"proced[eê]ncia em parte|procedente em parte", "Sentença: procedente em parte", "Avaliar recurso (prazo)"),
    (r"improced[eê]ncia|improcedente", "Sentença: improcedente", "Aguardar recurso da parte contrária"),
    (r"proced[eê]ncia|procedente", "Sentença: procedente", "Avaliar recurso (prazo)"),
    (r"senten[cç]a|julgad", "Sentença proferida", "Avaliar recurso (prazo)"),
    (r"conclus.*(julgamento|senten)", "Concluso para sentença", "Aguardar sentença"),
    (r"encerrad[ao] a instru|raz[oõ]es finais", "Instrução encerrada", "Aguardar sentença"),
    (r"per[ií]cia|laudo|perito", "Perícia", "Aguardar laudo / manifestar"),
    (r"audi[eê]ncia.*(realizada|conduzida)", "Audiência realizada", "Aguardar próxima fase"),
    (r"audi[eê]ncia.*(designada|redesignada|marcada)", "Audiência designada", "Aguardar audiência"),
    (r"contesta[cç]|defesa", "Defesa apresentada", "Aguardar instrução"),
    (r"cita[cç]|notifica[cç][aã]o inicial", "Citação", "Apresentar defesa"),
    (r"distribu", "Ação distribuída", "Aguardar citação/audiência"),
]


_AUTOR = {"Citação": "Aguardar a citação do réu", "Defesa apresentada": "Réplica / aguardar instrução",
          "Sentença: improcedente": "Avaliar recurso (prazo)", "Sentença: procedente": "Aguardar recurso da parte contrária"}


def _estagio_auto(movs, ultima=None, polo=None):
    textos = [f"{m.get('nome') or ''} {m.get('complemento') or ''}" for m in movs] or ([ultima] if ultima else [])
    for t in textos:
        for pad, est, prox in _ESTAGIOS:
            if re.search(pad, t, re.I):
                return est, (_AUTOR.get(est, prox) if polo == "autor" else prox)
    return (ultima or ""), ""


@app.route("/api/silenciados/<numero>", methods=["DELETE"])
@login_requerido()
def reativar_processo(numero):
    numero = re.sub(r"\D", "", numero)
    db.q("DELETE FROM silenciados WHERE numero = ?", numero)
    db.q("UPDATE intimacoes SET status = 'pendente' WHERE processo = ? AND status = 'silenciada'", numero)
    return jsonify({"ok": True})


@app.route("/api/orgaos")
@login_requerido()
def listar_orgaos():
    return jsonify(db.q("SELECT * FROM orgaos ORDER BY nome"))


# ---------------------------------------------------------------- conferência Diário x TecnoJuris
def _iso_br(d):
    m = re.match(r"(\d{2})/(\d{2})/(\d{4})", str(d or ""))
    return f"{m.group(3)}-{m.group(2)}-{m.group(1)}" if m else (str(d)[:10] if d else None)


@app.route("/api/robo/tecnojuris", methods=["POST"])
@login_requerido(permite_robo=True)
def receber_tecnojuris():
    """O robô manda o que leu no TecnoJuris (publicacoes.json da rotina)."""
    itens = (request.json or {}).get("itens") or []
    novas = 0
    for p in itens:
        numero = re.sub(r"\D", "", p.get("processo") or "")
        chave = "tj-" + (str(p.get("numero_tecnojuris") or "") or
                         hashlib.sha1((p.get("texto_bruto") or p.get("conteudo") or "").encode()).hexdigest()[:16])
        existe = db.one("SELECT importada FROM tj_publicacoes WHERE chave = ?", chave)
        db.q("INSERT OR REPLACE INTO tj_publicacoes (chave, processo, disponibilizacao, publicacao, diario, orgao, tipo, comunicacao_id, "
             "conteudo, recebido_em, importada) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)", chave, numero,
             _iso_br(p.get("disponibilizacao")), _iso_br(p.get("publicacao")), p.get("diario"), p.get("orgao"),
             p.get("tipo"), str(p.get("comunicacao_id") or "") or None, (p.get("conteudo") or "")[:8000], agora(),
             (existe or {}).get("importada") or 0)
        novas += 0 if existe else 1
    db.q("INSERT OR REPLACE INTO config (chave, valor) VALUES ('tecnojuris_recebido_em', ?)", agora())
    return jsonify({"ok": True, "recebidas": len(itens), "novas": novas})


@app.route("/api/conferencia")
@login_requerido()
def conferencia():
    desde = request.args.get("desde") or config("captura_desde")
    dj = db.q("SELECT d.comunicacao_id, d.intimacao_id, d.processo, d.disponibilizacao, i.dados FROM djen_ids d "
              "LEFT JOIN intimacoes i ON i.id = d.intimacao_id WHERE d.disponibilizacao >= ?", desde)
    tj = db.q("SELECT * FROM tj_publicacoes WHERE disponibilizacao >= ?", desde)
    ids_dj = {x["comunicacao_id"] for x in dj}
    chave_dj = {(x["processo"], x["disponibilizacao"]) for x in dj}
    casados_dj = set()
    ambos, so_tj = 0, []
    mudos = _silenciados()
    for t in tj:
        if t["processo"] in mudos:
            continue
        if t["comunicacao_id"] and t["comunicacao_id"] in ids_dj:
            ambos += 1; casados_dj.add(t["comunicacao_id"]); continue
        if (t["processo"], t["disponibilizacao"]) in chave_dj:
            ambos += 1
            casados_dj.update(x["comunicacao_id"] for x in dj if (x["processo"], x["disponibilizacao"]) ==
                              (t["processo"], t["disponibilizacao"]))
            continue
        so_tj.append({k: t[k] for k in ("chave", "processo", "disponibilizacao", "publicacao", "diario", "orgao", "tipo",
                                        "importada")} | {"numero_formatado": datajud.formatar(t["processo"]),
                                                         "conteudo": (t["conteudo"] or "")[:600]})
    chave_tj = {(t["processo"], t["disponibilizacao"]) for t in tj}
    so_dj, vistos = [], set()
    for x in dj:
        if x["processo"] in mudos:
            continue
        if x["comunicacao_id"] in casados_dj or (x["processo"], x["disponibilizacao"]) in chave_tj:
            continue
        if x["intimacao_id"] in vistos:
            continue
        vistos.add(x["intimacao_id"])
        try:
            d = json.loads(x["dados"] or "{}")
        except ValueError:
            d = {}
        so_dj.append({"intimacao_id": x["intimacao_id"], "processo": x["processo"], "disponibilizacao": x["disponibilizacao"],
                      "numero_formatado": datajud.formatar(x["processo"]), "orgao": d.get("orgao"),
                      "tipo_documento": d.get("tipo_documento")})
    return jsonify({"desde": desde, "djen": len({x["intimacao_id"] for x in dj}), "tecnojuris": len(tj), "ambos": ambos,
                    "so_djen": so_dj, "so_tecnojuris": so_tj, "tecnojuris_recebido_em": config("tecnojuris_recebido_em")})


@app.route("/api/conferencia/importar/<chave>", methods=["POST"])
@login_requerido()
def importar_tj(chave):
    """Publicação que só o TecnoJuris trouxe vira intimação a tratar."""
    t = db.one("SELECT * FROM tj_publicacoes WHERE chave = ?", chave)
    if not t:
        return erro("Publicação não encontrada.", 404)
    area = "trabalhista" if (t["processo"] or "")[13:14] == "5" else "civel"
    pub = t["publicacao"] or (intim.data_publicacao(t["disponibilizacao"]) if t["disponibilizacao"] else None)
    item = {"id": chave, "processo": t["processo"], "numero_formatado": datajud.formatar(t["processo"]),
            "tribunal": datajud.info_numero(t["processo"])["tribunal"] if len(t["processo"] or "") == 20 else "",
            "area": area, "orgao": t["orgao"], "classe": "", "tipo_documento": t["tipo"], "disponibilizacao": t["disponibilizacao"],
            "publicacao": pub, "partes": djen.partes_com_advogados(t["conteudo"]), "intimados": [],
            "texto": intim._texto_corpo(t["conteudo"]) or t["conteudo"], "link": None, "fonte": f"TecnoJuris ({t['diario'] or ''})"}
    item["sugestao"] = _sugestao(item)
    db.q("INSERT OR REPLACE INTO intimacoes (id, dados, status, criado_em, processo, disponibilizacao) VALUES (?, ?, 'pendente', ?, ?, ?)",
         chave, json.dumps(item, ensure_ascii=False), agora(), t["processo"], t["disponibilizacao"])
    db.q("UPDATE tj_publicacoes SET importada = 1 WHERE chave = ?", chave)
    return jsonify({"ok": True})


# ---------------------------------------------------------------- agenda (Google Agenda)
def _agenda_token():
    return hmac.new(app.config["SECRET_KEY"].encode(), b"agenda", hashlib.sha256).hexdigest()[:32]


def _eventos_agenda():
    rows = db.q("""SELECT pz.*, p.numero, p.orgao, p.parte_contraria, c.nome AS cliente, t.audiencia AS eh_audiencia
                   FROM prazos pz LEFT JOIN processos p ON p.id = pz.processo_id
                   LEFT JOIN clientes c ON c.id = p.cliente_id LEFT JOIN tipos_ato t ON t.id = pz.tipo_id
                   WHERE pz.status = 'aberto'""")
    evs = []
    for z in rows:
        num = datajud.formatar(z.get("numero")) if z.get("numero") else ""
        quem = z.get("cliente") or ""
        if z.get("eh_audiencia"):
            titulo = f"{z['descricao']} — {quem or num}".strip(" —")
        else:
            titulo = f"PRAZO: {z['descricao']} — {quem or num}".strip(" —")
        desc = [f"Processo: {num}" if num else "Sem processo vinculado",
                f"Cliente: {quem}" if quem else "", f"Parte contrária: {z.get('parte_contraria')}" if z.get("parte_contraria") else "",
                f"Órgão: {z.get('orgao')}" if z.get("orgao") else "",
                f"Vencimento: {z['vencimento']}" + (f" (portal: {z['vencimento_portal']})" if z.get("vencimento_portal") else ""),
                f"Publicação: {z['data_publicacao']}" if z.get("data_publicacao") else "",
                f"Link da audiência: {z['link_audiencia']}" if z.get("link_audiencia") else "",
                f"Obs.: {z['observacoes']}" if z.get("observacoes") else "", "JurídicoSmart"]
        evs.append({"id": f"js-prazo-{z['id']}", "titulo": titulo, "data": z["prazo_interno"],
                    "hora": z.get("hora") if z.get("eh_audiencia") else None,
                    "local": z.get("endereco") or (z.get("orgao") if z.get("eh_audiencia") else None),
                    "descricao": "\n".join(x for x in desc if x), "atualizado_em": z.get("atualizado_em")})
    return evs


@app.route("/api/agenda/link")
@login_requerido()
def agenda_link():
    base = request.host_url.rstrip("/")
    k = _agenda_token()
    return jsonify({"json": f"{base}/api/agenda/feed?k={k}", "ics": f"{base}/agenda.ics?k={k}"})


@app.route("/api/agenda/feed")
def agenda_feed():
    if not (_robo_ok() or hmac.compare_digest(request.args.get("k", ""), _agenda_token())):
        return erro("Acesso negado.", 403)
    return jsonify({"eventos": _eventos_agenda(), "gerado_em": agora()})


@app.route("/agenda.ics")
def agenda_ics():
    if not hmac.compare_digest(request.args.get("k", ""), _agenda_token()):
        return erro("Acesso negado.", 403)
    esc_ = lambda t: (t or "").replace("\\", "\\\\").replace(";", "\\;").replace(",", "\\,").replace("\n", "\\n")
    linhas = ["BEGIN:VCALENDAR", "VERSION:2.0", "PRODID:-//JuridicoSmart//PT-BR", "X-WR-CALNAME:JurídicoSmart",
              "X-WR-TIMEZONE:America/Sao_Paulo"]
    for e in _eventos_agenda():
        d = e["data"].replace("-", "")
        linhas += ["BEGIN:VEVENT", f"UID:{e['id']}@juridicosmart", f"SUMMARY:{esc_(e['titulo'])}",
                   f"DESCRIPTION:{esc_(e['descricao'])}"]
        if e["hora"]:
            h = e["hora"].replace(":", "")
            fimh = f"{(int(h[:2]) + 1) % 24:02d}{h[2:]}"
            linhas += [f"DTSTART;TZID=America/Sao_Paulo:{d}T{h}00", f"DTEND;TZID=America/Sao_Paulo:{d}T{fimh}00"]
        else:
            linhas += [f"DTSTART;VALUE=DATE:{d}"]
        if e["local"]:
            linhas.append(f"LOCATION:{esc_(e['local'])}")
        linhas.append("END:VEVENT")
    linhas.append("END:VCALENDAR")
    return app.response_class("\r\n".join(linhas), mimetype="text/calendar")


db.init_db()

if __name__ == "__main__":
    app.run(host="0.0.0.0", port=int(os.environ.get("PORT", 5000)), debug=False)

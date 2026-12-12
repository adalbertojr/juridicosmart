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
    PERMANENT_SESSION_LIFETIME=timedelta(days=30),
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
CAMPOS_EDITAVEIS = ["polo", "area", "parte_contraria", "valor_causa", "situacao", "observacoes"] + CAMPOS_FICHA + CAMPOS_DJEN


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
          (SELECT MIN(prazo_interno) FROM prazos pz WHERE pz.processo_id = p.id AND pz.status = 'aberto') AS proximo_prazo
        FROM processos p LEFT JOIN clientes c ON c.id = p.cliente_id
        ORDER BY c.nome, p.numero""")
    for r in rows:
        r["numero_formatado"] = datajud.formatar(r["numero"])
    return jsonify(rows)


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
    db.batch([("DELETE FROM movimentos WHERE processo_id = ?", [pid]),
              ("DELETE FROM pedidos WHERE processo_id = ?", [pid]),
              ("DELETE FROM iniciais WHERE processo_id = ?", [pid]),
              ("DELETE FROM publicacoes WHERE processo_id = ?", [pid]),
              ("DELETE FROM prazos WHERE processo_id = ?", [pid]),
              ("DELETE FROM processos WHERE id = ?", [pid])])
    return jsonify({"ok": True})


# ---------------------------------------------------------------- robô local (dados que só existem logado)
@app.route("/api/robo/pendentes")
@login_requerido(permite_robo=True)
def robo_pendentes():
    """Processos cuja ficha ainda não tem valor da causa vindo do próprio sistema do tribunal."""
    if request.args.get("fila"):
        rows = db.q("""SELECT p.id, p.numero, p.tribunal, p.sistema, p.grau,
                         CASE WHEN i.processo_id IS NULL THEN 1 ELSE 0 END AS precisa_inicial
                       FROM processos p LEFT JOIN iniciais i ON i.processo_id = p.id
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
def _validar_prazo(d):
    if not d.get("descricao"):
        raise ValueError("Informe a descrição do prazo (ex.: Contestação, Recurso Ordinário).")
    if not d.get("data_publicacao"):
        raise ValueError("Informe a data de publicação no Diário (TecnoJuris).")
    dias = int(d.get("dias") or 0)
    contagem = d.get("contagem") or "uteis"
    if contagem not in ("uteis", "corridos"):
        raise ValueError("Contagem inválida.")
    return dias, contagem, calc.calcular(d["data_publicacao"], dias, contagem, d.get("data_portal") or None)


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
    sql = """SELECT pz.*, p.numero, p.area, c.nome AS cliente FROM prazos pz
             LEFT JOIN processos p ON p.id = pz.processo_id LEFT JOIN clientes c ON c.id = p.cliente_id"""
    rows = db.q(sql + " WHERE pz.status = ? ORDER BY pz.prazo_interno", status) if status != "todos" \
        else db.q(sql + " ORDER BY pz.prazo_interno DESC")
    for r in rows:
        r["numero_formatado"] = datajud.formatar(r.get("numero"))
    return jsonify(rows)


@app.route("/api/prazos", methods=["POST"])
@login_requerido()
def criar_prazo():
    d = request.json or {}
    try:
        dias, contagem, r = _validar_prazo(d)
    except (ValueError, TypeError) as e:
        return erro(str(e))
    db.q("""INSERT INTO prazos (processo_id, descricao, dias, contagem, data_publicacao, vencimento, data_portal,
              vencimento_portal, prazo_interno, intimacao_id, observacoes, criado_em, atualizado_em)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
         d.get("processo_id") or None, d["descricao"], dias, contagem, d["data_publicacao"][:10], r["vencimento"],
         (d.get("data_portal") or None), r["vencimento_portal"], r["prazo_interno"], d.get("intimacao_id"),
         d.get("observacoes"), agora(), agora())
    if d.get("intimacao_id"):
        db.q("UPDATE intimacoes SET status = 'confirmada' WHERE id = ?", d["intimacao_id"])
    return jsonify({"ok": True, **r})


@app.route("/api/prazos/<int:zid>", methods=["PATCH"])
@login_requerido()
def editar_prazo(zid):
    d = request.json or {}
    if d.get("status") not in ("aberto", "cumprido", "descartado"):
        return erro("Status inválido.")
    db.q("UPDATE prazos SET status = ?, atualizado_em = ? WHERE id = ?", d["status"], agora(), zid)
    return jsonify({"ok": True})


@app.route("/api/prazos/<int:zid>", methods=["DELETE"])
@login_requerido()
def apagar_prazo(zid):
    db.q("DELETE FROM prazos WHERE id = ?", zid)
    return jsonify({"ok": True})


# ---------------------------------------------------------------- intimações (robô)
@app.route("/api/intimacoes")
@login_requerido()
def listar_intimacoes():
    out = []
    for row in db.q("SELECT dados, status FROM intimacoes WHERE status != 'apagada' ORDER BY criado_em DESC"):
        try:
            item = json.loads(row["dados"])
        except (TypeError, ValueError):
            item = {}
        item["status"] = row["status"]
        out.append(item)
    return jsonify(out)


@app.route("/api/intimacoes", methods=["POST"])
@login_requerido(permite_robo=True)
def salvar_intimacao():
    d = request.json or {}
    if not d.get("id"):
        return erro("Intimação sem id.")
    db.q("INSERT OR REPLACE INTO intimacoes (id, dados, status, criado_em) VALUES (?, ?, ?, ?)",
         str(d["id"]), json.dumps(d, ensure_ascii=False), d.get("status", "pendente"), agora())
    return jsonify({"ok": True})


@app.route("/api/intimacoes/<iid>/status", methods=["PATCH"])
@login_requerido()
def status_intimacao(iid):
    db.q("UPDATE intimacoes SET status = ? WHERE id = ?", (request.json or {}).get("status", "pendente"), iid)
    return jsonify({"ok": True})


db.init_db()

if __name__ == "__main__":
    app.run(host="0.0.0.0", port=int(os.environ.get("PORT", 5000)), debug=False)

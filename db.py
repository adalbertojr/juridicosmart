"""Camada de banco: Turso (libSQL via HTTP) em produção, SQLite local para testes.

Configuração por variáveis de ambiente (nunca no código):
  TURSO_URL   ex.: https://juridicosmart-xxxx.turso.io
  TURSO_TOKEN token de acesso do banco
Sem essas variáveis, usa o arquivo local definido em SQLITE_PATH (padrão: local.db).
"""
import os
import sqlite3
import threading

import requests

TURSO_URL = os.environ.get("TURSO_URL", "").rstrip("/")
TURSO_TOKEN = os.environ.get("TURSO_TOKEN", "")
SQLITE_PATH = os.environ.get("SQLITE_PATH", "local.db")

_lock = threading.Lock()
_conn = None


def _arg(v):
    if v is None:
        return {"type": "null"}
    if isinstance(v, bool):
        return {"type": "integer", "value": "1" if v else "0"}
    if isinstance(v, int):
        return {"type": "integer", "value": str(v)}
    if isinstance(v, float):
        return {"type": "float", "value": v}
    return {"type": "text", "value": str(v)}


def _val(cell):
    t = cell.get("type")
    if t == "null":
        return None
    if t == "integer":
        return int(cell["value"])
    if t == "float":
        return float(cell["value"])
    return cell.get("value")


def _turso(stmts):
    body = {"requests": [{"type": "execute", "stmt": {"sql": s, "args": [_arg(a) for a in args]}}
                         for s, args in stmts] + [{"type": "close"}]}
    r = requests.post(f"{TURSO_URL}/v3/pipeline",
                      headers={"Authorization": f"Bearer {TURSO_TOKEN}"},
                      json=body, timeout=20)
    r.raise_for_status()
    out = []
    for res in r.json()["results"][:len(stmts)]:
        if res.get("type") == "error":
            raise RuntimeError(res["error"].get("message", "erro no banco"))
        result = res["response"]["result"]
        cols = [c["name"] for c in result["cols"]]
        out.append([dict(zip(cols, [_val(c) for c in row])) for row in result["rows"]])
    return out


def _sqlite(stmts):
    global _conn
    with _lock:
        if _conn is None:
            _conn = sqlite3.connect(SQLITE_PATH, check_same_thread=False)
            _conn.row_factory = sqlite3.Row
        out = []
        for s, args in stmts:
            cur = _conn.execute(s, list(args))
            out.append([dict(r) for r in cur.fetchall()] if cur.description else [])
        _conn.commit()
        return out


def batch(stmts):
    """Executa vários comandos em sequência. stmts = [(sql, args), ...]"""
    stmts = [(s, tuple(a or ())) for s, a in stmts]
    return _turso(stmts) if TURSO_URL else _sqlite(stmts)


def q(sql, *args):
    return batch([(sql, args)])[0]


def one(sql, *args):
    rows = q(sql, *args)
    return rows[0] if rows else None


SCHEMA = [
    "CREATE TABLE IF NOT EXISTS auditoria (id INTEGER PRIMARY KEY AUTOINCREMENT, quando TEXT, acao TEXT, alvo TEXT, detalhe TEXT)",
    # já existentes (mantidas para compatibilidade com o robô)
    "CREATE TABLE IF NOT EXISTS intimacoes (id TEXT PRIMARY KEY, dados TEXT, status TEXT DEFAULT 'pendente', criado_em TEXT)",
    "CREATE TABLE IF NOT EXISTS agenda (id TEXT PRIMARY KEY, dados TEXT, done INTEGER DEFAULT 0, criado_em TEXT)",
    # módulo 1
    """CREATE TABLE IF NOT EXISTS clientes (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        nome TEXT NOT NULL UNIQUE,
        documento TEXT,
        observacoes TEXT,
        criado_em TEXT)""",
    """CREATE TABLE IF NOT EXISTS processos (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        numero TEXT NOT NULL UNIQUE,          -- 20 dígitos, sem máscara
        cliente_id INTEGER,
        polo TEXT,                            -- autor | reu
        area TEXT,                            -- trabalhista | civel | outra
        tribunal TEXT,
        sistema TEXT,
        grau TEXT,                            -- grau mais recente no DataJud
        classe TEXT,
        assuntos TEXT,
        orgao TEXT,
        data_ajuizamento TEXT,
        parte_contraria TEXT,
        polo_ativo TEXT,
        polo_passivo TEXT,
        outros_participantes TEXT,
        advogados TEXT,
        djen_atualizado_em TEXT,
        captura_solicitada_em TEXT,
        captura_concluida_em TEXT,
        captura_erro TEXT,
        inicial_solicitada_em TEXT,
        valor_causa REAL,
        valor_causa_fonte TEXT,               -- de onde veio (DJEN, eproc, PJe, manual)
        situacao TEXT DEFAULT 'ativo',        -- ativo | arquivado | encerrado
        observacoes TEXT,
        datajud_atualizado_em TEXT,
        ultima_movimentacao TEXT,
        ultima_movimentacao_data TEXT,
        criado_em TEXT,
        atualizado_em TEXT)""",
    """CREATE TABLE IF NOT EXISTS movimentos (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        processo_id INTEGER NOT NULL,
        grau TEXT,
        data_hora TEXT,
        codigo INTEGER,
        nome TEXT,
        complemento TEXT,
        UNIQUE(processo_id, grau, data_hora, codigo))""",
    """CREATE TABLE IF NOT EXISTS publicacoes (
        id TEXT PRIMARY KEY,                  -- id da comunicação no DJEN
        processo_id INTEGER NOT NULL,
        data TEXT,
        tribunal TEXT,
        orgao TEXT,
        tipo TEXT,
        texto TEXT,
        link TEXT,
        destinatarios TEXT)""",
    """CREATE TABLE IF NOT EXISTS tipos_ato (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        nome TEXT NOT NULL UNIQUE,
        dias INTEGER DEFAULT 0,
        contagem TEXT DEFAULT 'uteis',
        area TEXT DEFAULT 'ambas',            -- trabalhista | civel | ambas
        instancia INTEGER,                    -- 2 = leva ao 2º grau, 3 = leva ao 3º grau
        audiencia INTEGER DEFAULT 0,          -- 1 = evento com data/hora/local (audiência, perícia)
        ativo INTEGER DEFAULT 1,
        criado_em TEXT)""",
    """CREATE TABLE IF NOT EXISTS config (chave TEXT PRIMARY KEY, valor TEXT)""",
    """CREATE TABLE IF NOT EXISTS djen_ids (
        comunicacao_id TEXT PRIMARY KEY,      -- id da comunicação no Diário Nacional
        intimacao_id TEXT,
        processo TEXT,
        disponibilizacao TEXT)""",
    """CREATE TABLE IF NOT EXISTS tj_publicacoes (
        chave TEXT PRIMARY KEY,               -- nº do TecnoJuris (ou hash do texto)
        processo TEXT,
        disponibilizacao TEXT,
        publicacao TEXT,
        diario TEXT,
        orgao TEXT,
        tipo TEXT,
        comunicacao_id TEXT,
        conteudo TEXT,
        importada INTEGER DEFAULT 0,
        recebido_em TEXT)""",
    """CREATE TABLE IF NOT EXISTS orgaos (
        nome TEXT PRIMARY KEY,
        endereco TEXT,
        atualizado_em TEXT)""",
    """CREATE TABLE IF NOT EXISTS iniciais (
        processo_id INTEGER PRIMARY KEY,
        texto TEXT,
        trecho_pedidos TEXT,
        fonte TEXT,
        valor_causa REAL,
        baixado_em TEXT)""",
    """CREATE TABLE IF NOT EXISTS pedidos (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        processo_id INTEGER NOT NULL,
        ordem INTEGER,
        descricao TEXT NOT NULL,
        valor REAL,
        risco TEXT,                           -- provavel | possivel | remoto
        observacao TEXT,
        origem TEXT DEFAULT 'manual',         -- inicial (extraído) | manual
        editado INTEGER DEFAULT 0,
        criado_em TEXT,
        atualizado_em TEXT)""",
    """CREATE TABLE IF NOT EXISTS silenciados (numero TEXT PRIMARY KEY, criado_em TEXT, motivo TEXT)""",
    """CREATE TABLE IF NOT EXISTS robo_tokens (
        token_hash TEXT PRIMARY KEY,
        codigo TEXT NOT NULL,
        aprovado INTEGER DEFAULT 0,
        dispositivo TEXT,
        criado_em TEXT)""",
    """CREATE TABLE IF NOT EXISTS prazos (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        processo_id INTEGER,
        descricao TEXT NOT NULL,
        dias INTEGER NOT NULL,
        contagem TEXT DEFAULT 'uteis',        -- uteis | corridos
        data_publicacao TEXT NOT NULL,        -- data do Diário (TecnoJuris)
        vencimento TEXT NOT NULL,
        data_portal TEXT,                     -- cível: ciência no portal (Tema 1.180), opcional
        vencimento_portal TEXT,
        prazo_interno TEXT NOT NULL,          -- 1 dia útil antes do vencimento mais cedo
        status TEXT DEFAULT 'aberto',         -- aberto | cumprido | descartado
        intimacao_id TEXT,
        observacoes TEXT,
        criado_em TEXT,
        atualizado_em TEXT)""",
]


# colunas acrescentadas depois da criação (bancos antigos recebem via ALTER TABLE)
MIGRACOES_PRAZOS = ["tipo_id", "instancia", "hora", "endereco", "link_audiencia", "evento",
                    "resumo", "providencias", "peticao_url", "orientacao",
                    "protocolo_status", "protocolo_em"]  # entendimento, o que foi feito, minuta
MIGRACOES_INTIM = ["processo", "disponibilizacao", "prazo_id"]
MIGRACOES = [("processos", c) for c in
             ("polo_ativo", "polo_passivo", "outros_participantes", "advogados", "djen_atualizado_em",
              "valor_causa_fonte", "captura_solicitada_em", "captura_concluida_em", "captura_erro", "inicial_solicitada_em",
              "copia_tipo", "copia_arquivo", "copia_url", "copia_em",
              "partes_curto", "estagio", "proximo_passo")]


def init_db():
    batch([(s, ()) for s in SCHEMA])
    for tabela, lista in (("processos", [c for _, c in MIGRACOES]), ("prazos", MIGRACOES_PRAZOS),
                          ("intimacoes", MIGRACOES_INTIM)):
        cols = {r["name"] for r in q(f"PRAGMA table_info({tabela})")}
        for col in lista:
            if col not in cols:
                q(f"ALTER TABLE {tabela} ADD COLUMN {col} TEXT")
    from intimacoes import TIPOS_PADRAO
    from datetime import datetime
    batch([("INSERT OR IGNORE INTO tipos_ato (nome, dias, contagem, area, instancia, audiencia, criado_em) "
            "VALUES (?, ?, ?, ?, ?, ?, ?)", [n, d, c, a, i, au, datetime.now().isoformat(timespec="seconds")])
           for n, d, c, a, i, au in TIPOS_PADRAO])

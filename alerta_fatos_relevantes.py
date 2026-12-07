#!/usr/bin/env python3
"""Alerta de fatos relevantes da bolsa brasileira - MVP de trabalho de faculdade.

Fluxo: coleta -> protocolo novo? -> watchlist? -> relevante? -> resumo -> alerta -> historico

Modos:
  --simulacao        usa documentos ficticios (funciona sem internet; ideal para a aula)
  --cvm-zip ARQUIVO  le o zip do conjunto IPE da CVM baixado manualmente
  --cvm-ano 2026     baixa o zip do IPE direto da CVM (dado ATUALIZADO SEMANALMENTE,
                     nao e tempo real)

Saida: console sempre. No GitHub Actions, cada alerta vira uma Issue no repositorio
(quem segue o repositorio com "Watch" recebe a notificacao do proprio GitHub).

Somente biblioteca padrao do Python 3.9+.
"""
import argparse
import csv
import io
import json
import os
import sqlite3
import sys
import unicodedata
import urllib.parse
import urllib.request
import zipfile
from datetime import date, datetime, timedelta

# Bancos ao lado do script. A simulacao usa um banco separado para nao misturar
# documentos ficticios com o historico real.
PASTA = os.path.dirname(os.path.abspath(__file__))
DB_PATH = os.path.join(PASTA, "alertas.db")

# Trechos do nome da companhia que voce acompanha (sem acento, maiusculo).
WATCHLIST = ["DEMO", "PETROBRAS", "VALE", "WEG", "ITAU"]

# Regras de relevancia (script, sem IA). Peso 3 = alta, 2 = media.
CATEGORIAS_ALTA = ["fato relevante"]
PALAVRAS_ALTA = [
    "aquisicao", "fusao", "incorporacao", "cisao", "oferta publica",
    "recuperacao judicial", "falencia", "guidance", "projecao",
    "mudanca de controle", "desdobramento", "bonificacao",
]
PALAVRAS_MEDIA = [
    "dividendo", "juros sobre capital", "recompra", "diretoria",
    "resultado", "emissao", "debenture", "acordo",
]
# Comunicados de rotina que NAO devem gerar alerta.
IGNORAR = ["calendario de eventos", "reuniao da administracao", "outros comunicados"]

DOCS_SIMULACAO = [
    {"Protocolo_Entrega": "SIM-0001", "Versao": "1", "Nome_Companhia": "EMPRESA DEMO S.A.",
     "Categoria": "Fato Relevante", "Tipo": "", "Assunto": "Proposta de incorporacao de controlada",
     "Data_Entrega": "", "Link_Download": "https://exemplo.invalid/doc1"},
    {"Protocolo_Entrega": "SIM-0002", "Versao": "1", "Nome_Companhia": "EMPRESA DEMO S.A.",
     "Categoria": "Comunicado ao Mercado", "Tipo": "", "Assunto": "Calendario de eventos corporativos",
     "Data_Entrega": "", "Link_Download": "https://exemplo.invalid/doc2"},
    {"Protocolo_Entrega": "SIM-0003", "Versao": "1", "Nome_Companhia": "OUTRA EMPRESA FICTICIA S.A.",
     "Categoria": "Fato Relevante", "Tipo": "", "Assunto": "Aquisicao de participacao",
     "Data_Entrega": "", "Link_Download": "https://exemplo.invalid/doc3"},
    {"Protocolo_Entrega": "SIM-0004", "Versao": "1", "Nome_Companhia": "EMPRESA DEMO S.A.",
     "Categoria": "Aviso aos Acionistas", "Tipo": "", "Assunto": "Pagamento de juros sobre capital proprio",
     "Data_Entrega": "", "Link_Download": "https://exemplo.invalid/doc4"},
    {"Protocolo_Entrega": "SIM-0001", "Versao": "1", "Nome_Companhia": "EMPRESA DEMO S.A.",
     "Categoria": "Fato Relevante", "Tipo": "", "Assunto": "Proposta de incorporacao de controlada",
     "Data_Entrega": "", "Link_Download": "https://exemplo.invalid/doc1"},  # repetido de proposito
]


def norm(texto):
    """Minusculo e sem acento, para comparar regras."""
    t = unicodedata.normalize("NFKD", texto or "")
    return "".join(c for c in t if not unicodedata.combining(c)).lower()


# ---------- 1. Coleta ----------
def coletar_simulacao():
    hoje = date.today().isoformat()
    docs = []
    for d in DOCS_SIMULACAO:
        d = dict(d)
        d["Data_Entrega"] = hoje
        docs.append(d)
    return docs


def _ler_zip(conteudo_zip, desde):
    docs = []
    with zipfile.ZipFile(io.BytesIO(conteudo_zip)) as z:
        nome = next(n for n in z.namelist() if n.lower().endswith(".csv"))
        bruto = z.read(nome)
    try:
        texto = bruto.decode("utf-8")
    except UnicodeDecodeError:
        texto = bruto.decode("latin-1")
    for linha in csv.DictReader(io.StringIO(texto), delimiter=";"):
        if linha.get("Data_Entrega", "") >= desde:
            docs.append(linha)
    return docs


def coletar_cvm_zip(caminho, dias):
    desde = (date.today() - timedelta(days=dias)).isoformat()
    with open(caminho, "rb") as f:
        return _ler_zip(f.read(), desde)


def coletar_cvm_ano(ano, dias):
    url = f"https://dados.cvm.gov.br/dados/CIA_ABERTA/DOC/IPE/DADOS/ipe_cia_aberta_{ano}.zip"
    if not url.startswith("https://dados.cvm.gov.br/"):
        raise ValueError("URL inesperada")
    req = urllib.request.Request(url, headers={"User-Agent": "trabalho-faculdade-alerta/0.1"})
    with urllib.request.urlopen(req, timeout=60) as r:
        conteudo = r.read()
    desde = (date.today() - timedelta(days=dias)).isoformat()
    return _ler_zip(conteudo, desde)


# ---------- 2. Filtros (scripts) ----------
def abrir_banco(reset=False):
    con = sqlite3.connect(DB_PATH)
    if reset:  # apaga o historico de documentos ja processados
        con.execute("DROP TABLE IF EXISTS vistos")
    con.execute("""CREATE TABLE IF NOT EXISTS vistos(
        protocolo TEXT, versao TEXT, empresa TEXT, assunto TEXT, enviado_em TEXT,
        PRIMARY KEY(protocolo, versao))""")
    return con


def protocolo_novo(con, doc):
    cur = con.execute("SELECT 1 FROM vistos WHERE protocolo=? AND versao=?",
                      (doc.get("Protocolo_Entrega", ""), doc.get("Versao", "")))
    return cur.fetchone() is None


def na_watchlist(doc):
    nome = norm(doc.get("Nome_Companhia", "")).upper()
    return any(norm(w).upper() in nome for w in WATCHLIST)


def relevancia(doc):
    """Retorna (nivel, motivo). nivel: 3 alta, 2 media, 0 ignorar."""
    categoria = norm(doc.get("Categoria", ""))
    assunto = norm(doc.get("Assunto", ""))
    if any(i in assunto for i in IGNORAR):
        return 0, "comunicado de rotina"
    if any(c in categoria for c in CATEGORIAS_ALTA):
        return 3, "categoria: fato relevante"
    for p in PALAVRAS_ALTA:
        if p in assunto:
            return 3, f"palavra-chave: {p}"
    for p in PALAVRAS_MEDIA:
        if p in assunto:
            return 2, f"palavra-chave: {p}"
    return 0, "sem regra aplicavel"


# ---------- 3. Resumo (ponto de extensao para IA) ----------
def resumir(doc):
    """MVP: usa o Assunto. TODO (fase 2): baixar o PDF, extrair o texto e pedir
    um resumo de 2 linhas a um modelo de IA (por exemplo, a API do Claude)."""
    return doc.get("Assunto", "").strip() or "(sem assunto informado)"


# ---------- 4. Envio ----------
def montar_mensagem(doc, nivel, motivo):
    prioridade = "ALTA" if nivel >= 3 else "MEDIA"
    return (
        f"[ALERTA {prioridade}] {doc.get('Nome_Companhia', '?')}\n"
        f"{doc.get('Categoria', '')}: {resumir(doc)}\n"
        f"Regra: {motivo}\n"
        f"Documento: {doc.get('Link_Download', '')}"
    )


def enviar_telegram(msg):
    token = os.environ.get("TELEGRAM_TOKEN")
    chat = os.environ.get("TELEGRAM_CHAT_ID")
    if not token or not chat:
        return False
    dados = urllib.parse.urlencode({"chat_id": chat, "text": msg}).encode()
    url = f"https://api.telegram.org/bot{token}/sendMessage"
    try:
        urllib.request.urlopen(urllib.request.Request(url, data=dados), timeout=15)
        return True
    except Exception as e:  # nao derruba a demo se a rede falhar
        print(f"  (falha no Telegram: {e})")
        return False


def criar_issue(doc, nivel, motivo, msg):
    """Abre uma Issue no repositorio do GitHub. So funciona dentro do GitHub Actions,
    que fornece GITHUB_TOKEN e GITHUB_REPOSITORY (nenhuma senha pessoal e usada).
    Retorna None se nao estiver configurado, True se criou e False se falhou."""
    token = os.environ.get("GITHUB_TOKEN")
    repo = os.environ.get("GITHUB_REPOSITORY")
    if not token or not repo:
        return None
    prioridade = "alta" if nivel >= 3 else "media"
    marca = "[SIMULACAO] " if ARGS.simulacao else ""
    titulo = (f"{marca}[{prioridade.upper()}] {doc.get('Nome_Companhia', '?')}: "
              f"{resumir(doc)}")[:250]
    corpo = (
        ("> [!NOTE]\n> Dados ficticios de simulacao.\n\n" if ARGS.simulacao else "")
        + f"**Empresa:** {doc.get('Nome_Companhia', '?')}\n"
        + f"**Categoria:** {doc.get('Categoria', '')}\n"
        + f"**Assunto:** {resumir(doc)}\n"
        + f"**Entregue em:** {doc.get('Data_Entrega', '')}\n"
        + f"**Regra que disparou:** {motivo}\n\n"
        + f"[Abrir documento na CVM]({doc.get('Link_Download', '')})\n\n"
        + "---\n_Alerta informativo, nao e recomendacao de investimento. "
        + "Fonte: CVM. Trabalho academico._"
    )
    etiquetas = [f"alerta-{prioridade}"] + (["simulacao"] if ARGS.simulacao else [])
    dados = json.dumps({"title": titulo, "body": corpo, "labels": etiquetas}).encode()
    req = urllib.request.Request(
        f"https://api.github.com/repos/{repo}/issues", data=dados, method="POST",
        headers={"Authorization": f"Bearer {token}", "Accept": "application/vnd.github+json",
                 "User-Agent": "alerta-fatos-relevantes"})
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            print(f"  Issue criada: {json.load(r).get('html_url')}")
        return True
    except Exception as e:
        print(f"  (falha ao criar Issue: {e})")
        return False


# ---------- Pipeline ----------
def rodar(docs):
    con = abrir_banco(reset=ARGS.reset)
    contagem = {"coletados": len(docs), "repetidos": 0, "fora_watchlist": 0,
                "irrelevantes": 0, "alertas": 0}
    print(f"\n== {len(docs)} documentos coletados ==\n")
    for doc in docs:
        rotulo = f"{doc.get('Nome_Companhia', '?')} | {doc.get('Assunto', '')[:50]}"
        if not protocolo_novo(con, doc):
            contagem["repetidos"] += 1
            print(f"  descartado (ja processado): {rotulo}")
            continue
        if not na_watchlist(doc):
            contagem["fora_watchlist"] += 1
            print(f"  ignorado (fora da watchlist): {rotulo}")
            continue
        nivel, motivo = relevancia(doc)
        if nivel == 0:
            contagem["irrelevantes"] += 1
            print(f"  arquivado (sem alerta: {motivo}): {rotulo}")
        else:
            msg = montar_mensagem(doc, nivel, motivo)
            print("\n" + "-" * 60 + "\n" + msg + "\n" + "-" * 60)
            if criar_issue(doc, nivel, motivo, msg) is False:
                print("  (nao registrado no historico: sera tentado de novo na proxima execucao)\n")
                continue
            enviar_telegram(msg)  # opcional: so envia se TELEGRAM_* estiverem definidas
            contagem["alertas"] += 1
            print()
        con.execute("INSERT OR IGNORE INTO vistos VALUES (?,?,?,?,?)",
                    (doc.get("Protocolo_Entrega", ""), doc.get("Versao", ""),
                     doc.get("Nome_Companhia", ""), doc.get("Assunto", ""),
                     datetime.now().isoformat(timespec="seconds")))
        con.commit()
    con.close()
    print("Resumo:", contagem)


def main():
    global ARGS, DB_PATH
    if hasattr(sys.stdout, "reconfigure"):  # acentos corretos no terminal do Windows
        sys.stdout.reconfigure(encoding="utf-8")
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    g = p.add_mutually_exclusive_group(required=True)
    g.add_argument("--simulacao", action="store_true")
    g.add_argument("--cvm-zip", metavar="ARQUIVO")
    g.add_argument("--cvm-ano", type=int, metavar="ANO")
    p.add_argument("--dias", type=int, default=7, help="janela de dias (modos CVM)")
    p.add_argument("--reset", action="store_true", help="apaga o historico antes de rodar")
    ARGS = p.parse_args()

    if ARGS.simulacao:
        DB_PATH = os.path.join(PASTA, "simulacao.db")
        docs = coletar_simulacao()
    elif ARGS.cvm_zip:
        docs = coletar_cvm_zip(ARGS.cvm_zip, ARGS.dias)
    else:
        docs = coletar_cvm_ano(ARGS.cvm_ano, ARGS.dias)
    rodar(docs)


if __name__ == "__main__":
    main()

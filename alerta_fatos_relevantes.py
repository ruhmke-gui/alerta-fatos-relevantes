#!/usr/bin/env python3
"""Alerta de fatos relevantes da bolsa brasileira - trabalho de faculdade.

Fluxo: coleta -> protocolo novo? -> empresa acompanhada? -> relevante? -> resumo com IA
       -> alerta (Issue no GitHub, mencionando quem acompanha a empresa) -> historico

Modos:
  --simulacao        documentos ficticios (ideal para demonstrar na aula)
  --cvm-zip ARQUIVO  le o zip do conjunto IPE da CVM baixado manualmente
  --cvm-ano 2026     baixa o zip do IPE direto da CVM (dado ATUALIZADO SEMANALMENTE)

Empresas acompanhadas: empresas.json. Quem acompanha cada uma: inscricoes.json
(preenchido pelo formulario "Quero acompanhar empresas" do repositorio).

Resumo com IA: API do Google Gemini, plano gratuito (chave em GEMINI_API_KEY, guardada como
secret do GitHub, nunca no codigo). Sem chave, sem PDF ou com falha, o alerta sai com o assunto.

Biblioteca padrao do Python 3.9+; pypdf e opcional (extrai o texto do PDF).
"""
import argparse
import csv
import io
import json
import os
import sqlite3
import sys
import unicodedata
import urllib.error
import urllib.parse
import urllib.request
import zipfile
from datetime import date, datetime, timedelta

PASTA = os.path.dirname(os.path.abspath(__file__))
# A simulacao usa um banco separado para nao misturar documentos ficticios com o historico real.
DB_PATH = os.path.join(PASTA, "alertas.db")
ARQ_EMPRESAS = os.path.join(PASTA, "empresas.json")
ARQ_INSCRICOES = os.path.join(PASTA, "inscricoes.json")

# Modelos gratuitos do Gemini, em ordem de preferencia: se um nao existir ou estourar o
# limite do plano gratuito, tenta o proximo. MODELO_IA (variavel de ambiente) fixa um so.
MODELOS_IA = ([os.environ["MODELO_IA"]] if os.environ.get("MODELO_IA") else
              ["gemini-3.6-flash", "gemini-3.5-flash-lite", "gemini-3.1-flash-lite",
               "gemini-3-flash-preview"])
URL_IA = "https://generativelanguage.googleapis.com/v1beta/models/{modelo}:generateContent"
LIMITE_TEXTO = 30000  # caracteres do documento enviados a IA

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

# Dados FICTICIOS para a demonstracao. "Texto" faz o papel do PDF.
EMPRESA_DEMO = {"DEMO": {"nome": "Empresa Demo (ficticia)", "busca": ["EMPRESA DEMO"]}}
DOCS_SIMULACAO = [
    {"Protocolo_Entrega": "SIM-0001", "Versao": "1", "Nome_Companhia": "EMPRESA DEMO S.A.",
     "Categoria": "Fato Relevante", "Tipo": "", "Assunto": "Proposta de incorporacao de controlada",
     "Data_Entrega": "", "Link_Download": "https://exemplo.invalid/doc1",
     "Texto": ("FATO RELEVANTE (DOCUMENTO FICTICIO). A Empresa Demo S.A. informa que seu Conselho de "
               "Administracao aprovou proposta de incorporacao da controlada Demo Logistica Ltda., "
               "da qual detem 80% do capital. A operacao deve gerar sinergias estimadas em R$ 45 milhoes "
               "por ano a partir de 2028, principalmente com a reducao de despesas administrativas. "
               "Os acionistas minoritarios da controlada receberao 0,35 acao da Empresa Demo para cada "
               "acao detida. A proposta sera votada em assembleia geral extraordinaria em 20 de janeiro "
               "de 2027 e depende de aprovacao do CADE. A divida liquida consolidada nao se altera.")},
    {"Protocolo_Entrega": "SIM-0002", "Versao": "1", "Nome_Companhia": "EMPRESA DEMO S.A.",
     "Categoria": "Comunicado ao Mercado", "Tipo": "", "Assunto": "Calendario de eventos corporativos",
     "Data_Entrega": "", "Link_Download": "https://exemplo.invalid/doc2"},
    {"Protocolo_Entrega": "SIM-0003", "Versao": "1", "Nome_Companhia": "OUTRA EMPRESA FICTICIA S.A.",
     "Categoria": "Fato Relevante", "Tipo": "", "Assunto": "Aquisicao de participacao",
     "Data_Entrega": "", "Link_Download": "https://exemplo.invalid/doc3"},
    {"Protocolo_Entrega": "SIM-0004", "Versao": "1", "Nome_Companhia": "EMPRESA DEMO S.A.",
     "Categoria": "Aviso aos Acionistas", "Tipo": "", "Assunto": "Pagamento de juros sobre capital proprio",
     "Data_Entrega": "", "Link_Download": "https://exemplo.invalid/doc4",
     "Texto": ("AVISO AOS ACIONISTAS (DOCUMENTO FICTICIO). A Empresa Demo S.A. comunica o pagamento de "
               "juros sobre capital proprio de R$ 0,42 por acao, valor bruto, com retencao de 15% de "
               "imposto de renda na fonte. Tem direito quem for acionista em 15 de dezembro de 2026; as "
               "acoes passam a ser negociadas 'ex-juros' a partir de 16 de dezembro. O pagamento sera "
               "feito em 30 de abril de 2027. No ano, o total distribuido soma R$ 1,10 por acao, contra "
               "R$ 0,95 em 2025.")},
    {"Protocolo_Entrega": "SIM-0001", "Versao": "1", "Nome_Companhia": "EMPRESA DEMO S.A.",
     "Categoria": "Fato Relevante", "Tipo": "", "Assunto": "Proposta de incorporacao de controlada",
     "Data_Entrega": "", "Link_Download": "https://exemplo.invalid/doc1"},  # repetido de proposito
]


def norm(texto):
    """Minusculo e sem acento, para comparar regras."""
    t = unicodedata.normalize("NFKD", texto or "")
    return "".join(c for c in t if not unicodedata.combining(c)).lower()


def ler_json(caminho, padrao):
    try:
        with open(caminho, encoding="utf-8") as f:
            return json.load(f)
    except FileNotFoundError:
        return padrao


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


def empresa_acompanhada(doc, empresas):
    """Retorna a chave da empresa em empresas.json (ex.: 'SANEPAR') ou None."""
    nome = norm(doc.get("Nome_Companhia", "")).upper()
    for chave, info in empresas.items():
        if any(norm(b).upper() in nome for b in info["busca"]):
            return chave
    return None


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


# ---------- 3. Resumo com IA ----------
def titulo_doc(doc):
    """Assunto do documento; se vier vazio da CVM, usa categoria/tipo/especie."""
    assunto = (doc.get("Assunto") or "").strip()
    if assunto:
        return assunto
    partes = [doc.get(k, "").strip() for k in ("Categoria", "Tipo", "Especie")]
    return " - ".join(p for p in partes if p) or "(sem assunto informado)"


def texto_do_documento(doc):
    """Texto do documento: o campo 'Texto' na simulacao; o PDF da CVM nos modos reais."""
    if doc.get("Texto"):
        return doc["Texto"]
    link = doc.get("Link_Download", "")
    if not link.startswith("https://www.rad.cvm.gov.br/"):
        return ""
    try:
        from pypdf import PdfReader  # opcional
    except ImportError:
        print("  (pypdf nao instalado: resumo sem o texto do PDF)")
        return ""
    try:
        req = urllib.request.Request(link, headers={"User-Agent": "trabalho-faculdade-alerta/0.1"})
        with urllib.request.urlopen(req, timeout=60) as r:
            conteudo = r.read()
        if not conteudo.startswith(b"%PDF"):
            return ""
        paginas = PdfReader(io.BytesIO(conteudo)).pages
        return "\n".join(p.extract_text() or "" for p in paginas)
    except Exception as e:
        print(f"  (nao foi possivel ler o PDF: {e})")
        return ""


INSTRUCOES_IA = """Voce escreve alertas para o pequeno investidor pessoa fisica, em portugues do Brasil,
a partir de um documento oficial entregue por uma empresa a CVM.
Responda em Markdown, com estas secoes e nada mais:

### O que aconteceu
(2 a 3 frases simples, sem jargao)

### Numeros-chave
(ate 5 itens com os numeros mais importantes e o que significam; se nao houver numeros, diga)

### Por que importa
(2 a 3 frases: o efeito provavel para o acionista, como caixa, lucro, dividendos, risco ou divida)

### Pontos de atencao
(1 a 3 itens: premissas, incertezas, aprovacoes pendentes, prazos)

### O que acompanhar
(1 a 3 itens: proximos eventos ou datas citados)

Regras: use somente informacoes do documento; nao invente numeros; se algo nao estiver claro, diga.
Nao recomende comprar, vender ou manter. Maximo de 250 palavras. O texto pode ter acentos
quebrados pela extracao do PDF: interprete normalmente."""


def resumo_ia(doc):
    """Pede o resumo ao Gemini. Retorna Markdown ou None (sem chave, sem texto ou falha)."""
    chave = os.environ.get("GEMINI_API_KEY")
    if not chave:
        return None
    texto = texto_do_documento(doc)
    if not texto.strip():
        return None
    pedido = (f"Empresa: {doc.get('Nome_Companhia', '')}\nCategoria: {doc.get('Categoria', '')}\n"
              f"Assunto: {titulo_doc(doc)}\nData de entrega: {doc.get('Data_Entrega', '')}\n\n"
              f"Documento:\n{texto[:LIMITE_TEXTO]}")
    dados = json.dumps({
        "systemInstruction": {"parts": [{"text": INSTRUCOES_IA}]},
        "contents": [{"role": "user", "parts": [{"text": pedido}]}],
        "generationConfig": {"temperature": 0.2, "maxOutputTokens": 4096},
    }).encode()
    for modelo in MODELOS_IA:
        req = urllib.request.Request(URL_IA.format(modelo=modelo), data=dados, method="POST",
                                     headers={"x-goog-api-key": chave,
                                              "Content-Type": "application/json"})
        bruto = b""
        try:
            with urllib.request.urlopen(req, timeout=120) as r:
                bruto = r.read()
            partes = json.loads(bruto)["candidates"][0]["content"]["parts"]
            resumo = "".join(p.get("text", "") for p in partes if not p.get("thought")).strip()
            if resumo:
                print(f"  (resumo feito pelo modelo {modelo})")
                return resumo
            print(f"  ({modelo} respondeu sem texto: {bruto[:300]!r})")
        except urllib.error.HTTPError as e:  # 404 = modelo nao existe; 429 = limite gratuito
            print(f"  ({modelo} indisponivel: HTTP {e.code} {e.read()[:200]!r})")
        except Exception as e:
            print(f"  ({modelo} falhou: {e} | resposta: {bruto[:200]!r})")
    print("  (resumo com IA indisponivel: o alerta sai com o assunto)")
    return None
    texto = texto_do_documento(doc)
    if not texto.strip():
        return None
    pedido = (f"Empresa: {doc.get('Nome_Companhia', '')}\nCategoria: {doc.get('Categoria', '')}\n"
              f"Assunto: {titulo_doc(doc)}\nData de entrega: {doc.get('Data_Entrega', '')}\n\n"
              f"Documento:\n{texto[:LIMITE_TEXTO]}")
    dados = json.dumps({
        "model": MODELO_IA, "temperature": 0.2, "max_tokens": 900,
        "messages": [{"role": "system", "content": INSTRUCOES_IA},
                     {"role": "user", "content": pedido}],
    }).encode()
    req = urllib.request.Request(URL_IA, data=dados, method="POST", headers={
        "Authorization": f"Bearer {token}", "Content-Type": "application/json",
        "Accept": "application/json"})
    bruto = b""
    try:
        with urllib.request.urlopen(req, timeout=90) as r:
            bruto = r.read()
        return json.loads(bruto)["choices"][0]["message"]["content"].strip()
    except urllib.error.HTTPError as e:  # sem IA o alerta sai mesmo assim, com o assunto
        print(f"  (resumo com IA indisponivel: HTTP {e.code} {e.read()[:300]!r})")
    except Exception as e:
        print(f"  (resumo com IA indisponivel: {e} | resposta: {bruto[:300]!r})")
    return None


# ---------- 4. Envio ----------
def montar_mensagem(doc, nivel, motivo):
    prioridade = "ALTA" if nivel >= 3 else "MEDIA"
    return (
        f"[ALERTA {prioridade}] {doc.get('Nome_Companhia', '?')}\n"
        f"{doc.get('Categoria', '')}: {titulo_doc(doc)}\n"
        f"Regra: {motivo}\n"
        f"Documento: {doc.get('Link_Download', '')}"
    )


def montar_issue(doc, nivel, motivo, empresa, resumo, seguidores):
    prioridade = "alta" if nivel >= 3 else "media"
    marca = "[SIMULACAO] " if ARGS.simulacao else ""
    titulo = (f"{marca}[{prioridade.upper()}] {doc.get('Nome_Companhia', '?')}: "
              f"{titulo_doc(doc)}")[:250]
    partes = []
    if ARGS.simulacao:
        partes.append("> [!NOTE]\n> Dados fictícios de simulação.\n")
    if seguidores:
        partes.append("🔔 Quem acompanha esta empresa: " + " ".join(f"@{u}" for u in seguidores) + "\n")
    if resumo:
        partes.append(resumo + "\n\n_Resumo gerado por IA a partir do documento: pode conter erros; "
                      "confira no documento original._\n")
    else:
        partes.append(f"**Assunto:** {titulo_doc(doc)}\n\n_(Resumo com IA indisponível nesta execução.)_\n")
    partes.append(
        "---\n"
        f"**Empresa:** {doc.get('Nome_Companhia', '?')} · **Categoria:** {doc.get('Categoria', '')} · "
        f"**Entregue em:** {doc.get('Data_Entrega', '')} · **Versão:** {doc.get('Versao', '')}\n"
        f"**Regra que disparou:** {motivo}\n\n"
        f"[Abrir documento original na CVM]({doc.get('Link_Download', '')})\n\n"
        "_Alerta informativo, não é recomendação de investimento. Fonte: CVM. Trabalho acadêmico._"
    )
    etiquetas = [f"alerta-{prioridade}", f"empresa-{empresa.lower()}"]
    if ARGS.simulacao:
        etiquetas.append("simulacao")
    return titulo, "\n".join(partes), etiquetas


def criar_issue(titulo, corpo, etiquetas):
    """Abre uma Issue no repositorio. So funciona no GitHub Actions (GITHUB_TOKEN e
    GITHUB_REPOSITORY). Retorna None se nao estiver configurado, True se criou, False se falhou."""
    token = os.environ.get("GITHUB_TOKEN")
    repo = os.environ.get("GITHUB_REPOSITORY")
    if not token or not repo:
        return None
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


# ---------- Pipeline ----------
def rodar(docs, empresas, inscricoes):
    con = abrir_banco(reset=ARGS.reset)
    contagem = {"coletados": len(docs), "repetidos": 0, "fora_da_lista": 0,
                "irrelevantes": 0, "alertas": 0}
    print(f"\n== {len(docs)} documentos coletados | empresas: {', '.join(empresas)} ==\n")
    for doc in docs:
        rotulo = f"{doc.get('Nome_Companhia', '?')} | {titulo_doc(doc)[:50]}"
        if not protocolo_novo(con, doc):
            contagem["repetidos"] += 1
            print(f"  descartado (ja processado): {rotulo}")
            continue
        empresa = empresa_acompanhada(doc, empresas)
        if not empresa:
            contagem["fora_da_lista"] += 1
            continue  # a maioria dos documentos cai aqui; nao polui o log
        nivel, motivo = relevancia(doc)
        if nivel == 0:
            contagem["irrelevantes"] += 1
            print(f"  arquivado (sem alerta: {motivo}): {rotulo}")
        else:
            msg = montar_mensagem(doc, nivel, motivo)
            print("\n" + "-" * 60 + "\n" + msg)
            resumo = resumo_ia(doc)
            if resumo:
                print("\n" + resumo)
            print("-" * 60)
            titulo, corpo, etiquetas = montar_issue(doc, nivel, motivo, empresa, resumo,
                                                    inscricoes.get(empresa, []))
            if criar_issue(titulo, corpo, etiquetas) is False:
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

    empresas = ler_json(ARQ_EMPRESAS, {})
    inscricoes = ler_json(ARQ_INSCRICOES, {})
    if ARGS.simulacao:
        DB_PATH = os.path.join(PASTA, "simulacao.db")
        empresas = {**empresas, **EMPRESA_DEMO}
        docs = coletar_simulacao()
    elif ARGS.cvm_zip:
        docs = coletar_cvm_zip(ARGS.cvm_zip, ARGS.dias)
    else:
        docs = coletar_cvm_ano(ARGS.cvm_ano, ARGS.dias)
    rodar(docs, empresas, inscricoes)


if __name__ == "__main__":
    main()

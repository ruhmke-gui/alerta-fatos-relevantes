#!/usr/bin/env python3
"""Alerta de fatos relevantes da bolsa brasileira - trabalho de faculdade.

Fluxo: coleta -> protocolo novo? -> empresa acompanhada? -> relevante? -> resumo com IA
       -> alerta (Issue no GitHub em formato de boletim, mencionando quem acompanha) -> historico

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
import html
import io
import json
import os
import re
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
    "resultado", "emissao", "debenture", "acordo", "aumento de capital", "aumento do capital",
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


def tem_palavra(texto, palavra):
    """A palavra aparece e nao esta negada: 'sem bonificacao' nao conta como bonificacao."""
    return re.search(r"(?<!\bsem )(?<!\bnao )(?<!\bnem )" + re.escape(palavra), texto) is not None


def relevancia(doc):
    """Retorna (nivel, motivo). nivel: 3 alta, 2 media, 0 ignorar."""
    categoria = norm(doc.get("Categoria", ""))
    assunto = norm(doc.get("Assunto", ""))
    if any(i in assunto for i in IGNORAR):
        return 0, "comunicado de rotina"
    if any(c in categoria for c in CATEGORIAS_ALTA):
        return 3, "categoria: fato relevante"
    for p in PALAVRAS_ALTA:
        if tem_palavra(assunto, p):
            return 3, f"palavra-chave: {p}"
    for p in PALAVRAS_MEDIA:
        if tem_palavra(assunto, p):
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
Responda SOMENTE com JSON valido, neste formato:
{"manchete": "uma frase curta (ate 90 caracteres) com o fato principal e o numero mais importante",
 "o_que_aconteceu": "2 a 3 frases simples, sem jargao",
 "numeros": [{"valor": "R$ 1,2 bi", "significado": "o que o numero representa, em ate 12 palavras"}],
 "por_que_importa": "2 frases: efeito provavel para o acionista (caixa, lucro, dividendos, risco, divida)",
 "atencao": ["1 a 3 pontos curtos: premissas, incertezas, aprovacoes pendentes"],
 "acompanhar": [{"data": "dd/mm/aaaa ou periodo", "evento": "o que acontece"}]}
Ate 4 numeros, e so os que ajudam o investidor a medir o efeito: valores em R$, valor por acao,
percentuais, quantidades de acoes, prazos de pagamento. NAO inclua numeros de ordem (ex.: "130a
assembleia"), numeros de artigos ou resolucoes, multas processuais, CNPJ ou horarios. Datas vao
so em "acompanhar", nunca em "numeros".
"por_que_importa" deve ser especifico deste documento: ligue um numero ou fato concreto ao efeito
para o acionista e compare com algo do documento quando houver (ex.: ano anterior, tamanho da divida).
Evite frases que serviriam para qualquer empresa (ex.: "pode pressionar a divida no curto prazo").
Se o documento nao permitir avaliar o efeito, diga isso em uma frase.
Use somente informacoes do documento; nao invente; listas podem ficar vazias.
Nao recomende comprar, vender ou manter. O texto pode ter acentos quebrados pela extracao do PDF:
interprete normalmente."""
CAMPOS_IA = ("manchete", "o_que_aconteceu", "numeros", "por_que_importa", "atencao", "acompanhar")


def resumo_ia(doc):
    """Pede o resumo ao Gemini. Retorna um dict com CAMPOS_IA ou None (sem chave, sem texto ou falha)."""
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
        "generationConfig": {"temperature": 0.2, "maxOutputTokens": 4096,
                             "responseMimeType": "application/json"},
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
            texto_ia = "".join(p.get("text", "") for p in partes if not p.get("thought")).strip()
            resumo = json.loads(texto_ia)
            if isinstance(resumo, dict) and resumo.get("manchete") and resumo.get("o_que_aconteceu"):
                for campo in ("numeros", "atencao", "acompanhar"):
                    if not isinstance(resumo.get(campo), list):
                        resumo[campo] = []
                print(f"  (resumo feito pelo modelo {modelo})")
                return resumo
            print(f"  ({modelo} respondeu fora do formato: {texto_ia[:300]!r})")
        except urllib.error.HTTPError as e:  # 404 = modelo nao existe; 429 = limite gratuito
            print(f"  ({modelo} indisponivel: HTTP {e.code} {e.read()[:200]!r})")
        except Exception as e:
            print(f"  ({modelo} falhou: {e} | resposta: {bruto[:200]!r})")
    print("  (resumo com IA indisponivel: o alerta sai com o assunto)")
    return None


def resumo_texto(r):
    """Resumo em texto corrido, para o terminal e o log do GitHub Actions."""
    linhas = [r["manchete"], "", r["o_que_aconteceu"]]
    linhas += [f"  * {n.get('valor', '')}: {n.get('significado', '')}" for n in r["numeros"]]
    linhas += ["", "Por que importa: " + r.get("por_que_importa", "")]
    linhas += [f"  ! {a}" for a in r["atencao"]]
    linhas += [f"  > {a.get('data', '')}: {a.get('evento', '')}" for a in r["acompanhar"]]
    return "\n".join(linhas)


# ---------- 4. Envio ----------
def montar_mensagem(doc, nivel, motivo):
    prioridade = "ALTA" if nivel >= 3 else "MEDIA"
    return (
        f"[ALERTA {prioridade}] {doc.get('Nome_Companhia', '?')}\n"
        f"{doc.get('Categoria', '')}: {titulo_doc(doc)}\n"
        f"Regra: {motivo}\n"
        f"Documento: {doc.get('Link_Download', '')}"
    )


# Tipo do documento, para a etiqueta do alerta (a primeira regra que bater vale).
TIPOS = [("Proventos", ["dividendo", "juros sobre capital", "provento"]),
         ("Recompra de ações", ["recompra", "acoes de emissao da propria"]),
         ("Assembleia", ["assembleia", "age", "ago"]),
         ("Dívida", ["debenture", "financiamento", "emissao", "divida"]),
         ("Resultado", ["resultado", "itr", "dfp", "release"]),
         ("Esclarecimento", ["esclarecimento", "noticia"])]


def tipo_doc(doc):
    if "fato relevante" in norm(doc.get("Categoria", "")):
        return "Fato relevante"
    palavras = set(norm(titulo_doc(doc) + " " + doc.get("Categoria", "")).replace("/", " ").split())
    texto = norm(titulo_doc(doc) + " " + doc.get("Categoria", ""))
    for tipo, chaves in TIPOS:
        if any((c in palavras) if " " not in c and len(c) <= 3 else (c in texto) for c in chaves):
            return tipo
    return doc.get("Categoria", "") or "Comunicado"


def data_br(iso):
    """2026-12-02 -> 02/12/2026 (devolve como veio se nao for data ISO)."""
    return f"{iso[8:10]}/{iso[5:7]}/{iso[:4]}" if len(iso) >= 10 and iso[4] == "-" else iso


def ja_passou(data_txt, hoje=None):
    """True se a data (dd/mm/aaaa) ja passou. Periodos e textos livres contam como futuros."""
    m = re.fullmatch(r"(\d{1,2})/(\d{1,2})/(\d{4})", str(data_txt or "").strip())
    if not m:
        return False
    try:
        return date(int(m[3]), int(m[2]), int(m[1])) < (hoje or date.today())
    except ValueError:
        return False


def celula(texto):
    """Texto seguro dentro de uma tabela HTML/Markdown da Issue."""
    return html.escape(str(texto or "")).replace("|", "&#124;").replace("\n", " ")


def montar_issue(doc, nivel, motivo, empresa, resumo, seguidores, nome_empresa=None):
    """Issue no formato de boletim: manchete, numeros em destaque, por que importa, atencao,
    proximas datas e link para o original. Sem resumo da IA, sai com o assunto do documento."""
    prioridade = "alta" if nivel >= 3 else "media"
    marca = "[SIMULACAO] " if ARGS.simulacao else ""
    nome = (nome_empresa or doc.get("Nome_Companhia", "?")).split(" (")[0]  # "MBRF (Marfrig + BRF)" -> "MBRF"
    tipo = tipo_doc(doc)
    manchete = resumo["manchete"] if resumo else titulo_doc(doc)
    titulo = f"{marca}{'🔴' if nivel >= 3 else '🟡'} {nome} · {tipo}: {manchete}"[:250]
    link = doc.get("Link_Download", "")

    p = []
    if ARGS.simulacao:
        p.append("> [!NOTE]\n> Dados fictícios de simulação.\n")
    p.append(f"**{nome}** &nbsp;·&nbsp; `{tipo}` &nbsp;·&nbsp; prioridade {'alta' if nivel >= 3 else 'média'} "
             f"&nbsp;·&nbsp; entregue à CVM em {data_br(doc.get('Data_Entrega', ''))}")
    if seguidores:
        p.append("🔔 Quem acompanha: " + " ".join(f"@{u}" for u in seguidores))
    p.append(f"## {manchete}")

    if resumo:
        p.append(resumo["o_que_aconteceu"])
        nums = [n for n in resumo["numeros"] if isinstance(n, dict) and n.get("valor")
                and not re.fullmatch(r"\d+\s*[ªºoa]?|\d{1,2}/\d{1,2}(/\d{2,4})?",
                                     str(n["valor"]).strip())][:4]  # sem "130ª" nem datas soltas
        if nums:  # numeros em blocos de destaque, dois por linha
            linhas = []
            for i in range(0, len(nums), 2):
                cels = "".join(f'<td width="50%"><h3>{celula(n["valor"])}</h3>{celula(n.get("significado"))}</td>'
                               for n in nums[i:i + 2])
                linhas.append(f"<tr>{cels}</tr>")
            p.append("<table>" + "".join(linhas) + "</table>")
        if resumo.get("por_que_importa"):
            p.append(f"> 💡 **Por que importa.** {resumo['por_que_importa']}")
        aten = [a for a in resumo["atencao"] if a][:3]
        if aten:
            p.append("> ⚠️ **Atenção**\n>\n" + "\n".join(f"> - {a}" for a in aten))
        datas = [a for a in resumo["acompanhar"] if isinstance(a, dict) and a.get("evento")][:4]
        if datas:  # datas vencidas ficam riscadas: a base da CVM chega com ate uma semana de atraso
            linhas = []
            for a in datas:
                if ja_passou(a.get("data")):
                    linhas.append(f"| ~~{celula(a.get('data'))}~~ <sub>já passou</sub> | ~~{celula(a['evento'])}~~ |")
                else:
                    linhas.append(f"| **{celula(a.get('data'))}** | {celula(a['evento'])} |")
            p.append("### 📅 Datas\n\n| Quando | O que acontece |\n|:--|:--|\n" + "\n".join(linhas))
    else:
        p.append(f"**Assunto:** {titulo_doc(doc)}\n\n_Resumo com IA indisponível nesta execução: "
                 "leia o documento original._")

    p.append(f"### [📄 Ler o documento original na CVM]({link})")
    aviso = "Resumo gerado por IA a partir do documento: pode conter erros, confira no original. " if resumo else ""
    p.append(f"<sub>{aviso}Alerta informativo, não é recomendação de investimento. "
             "Fonte: CVM. Trabalho acadêmico.</sub>")
    p.append("<details><summary>Detalhes técnicos</summary>\n\n"
             f"- **Empresa na CVM:** {doc.get('Nome_Companhia', '?')}\n"
             f"- **Categoria:** {doc.get('Categoria', '')}\n"
             f"- **Assunto original:** {titulo_doc(doc)}\n"
             f"- **Protocolo:** {doc.get('Protocolo_Entrega', '')} (versão {doc.get('Versao', '')})\n"
             f"- **Regra que disparou:** {motivo}\n\n</details>")

    etiquetas = [f"alerta-{prioridade}", f"empresa-{empresa.lower()}"]
    if ARGS.simulacao:
        etiquetas.append("simulacao")
    return titulo, "\n\n".join(p), etiquetas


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
                print("\n" + resumo_texto(resumo))
            print("-" * 60)
            titulo, corpo, etiquetas = montar_issue(doc, nivel, motivo, empresa, resumo,
                                                    inscricoes.get(empresa, []),
                                                    empresas[empresa].get("nome"))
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
    p.add_argument("--protocolos", default="",
                   help="so estes protocolos da CVM, separados por virgula (ex.: alertas escolhidos para a aula)")
    ARGS = p.parse_args()

    empresas = ler_json(ARQ_EMPRESAS, {})
    inscricoes = ler_json(ARQ_INSCRICOES, {})
    if ARGS.simulacao:
        DB_PATH = os.path.join(PASTA, "simulacao.db")
        empresas = {**empresas, **EMPRESA_DEMO}
        # Na demonstracao, a empresa ficticia avisa todos os inscritos, para a notificacao chegar.
        inscricoes = {**inscricoes, "DEMO": sorted({u for us in inscricoes.values() for u in us})}
        docs = coletar_simulacao()
    elif ARGS.cvm_zip:
        docs = coletar_cvm_zip(ARGS.cvm_zip, ARGS.dias)
    else:
        docs = coletar_cvm_ano(ARGS.cvm_ano, ARGS.dias)
    escolhidos = {x.strip() for x in ARGS.protocolos.split(",") if x.strip()}
    if escolhidos:
        docs = [d for d in docs if d.get("Protocolo_Entrega") in escolhidos]
    rodar(docs, empresas, inscricoes)


if __name__ == "__main__":
    main()

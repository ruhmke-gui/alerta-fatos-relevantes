#!/usr/bin/env python3
"""Registra as escolhas do formulario "Quero acompanhar empresas" em inscricoes.json.

Roda no GitHub Actions quando alguem abre ou edita uma Issue com a etiqueta "inscricao".
Entrada (variaveis de ambiente): ISSUE_BODY (texto do formulario) e AUTOR (usuario do GitHub).
Saida: inscricoes.json atualizado e resposta.md com a mensagem de confirmacao.
A ultima inscricao de cada pessoa substitui a anterior; sem nenhuma marcada, ela sai da lista.
"""
import json
import os
import re

PASTA = os.path.dirname(os.path.abspath(__file__))
ARQ_EMPRESAS = os.path.join(PASTA, "empresas.json")
ARQ_INSCRICOES = os.path.join(PASTA, "inscricoes.json")
MARCADO = re.compile(r"^\s*-\s*\[[xX]\]\s*(.+?)\s*$", re.MULTILINE)
USUARIO_VALIDO = re.compile(r"^[A-Za-z0-9-]{1,39}$")


def empresas_marcadas(corpo, empresas):
    """Chaves das empresas marcadas no formulario (compara com o 'nome' de empresas.json)."""
    rotulos = {m.lower() for m in MARCADO.findall(corpo or "")}
    return [chave for chave, info in empresas.items() if info["nome"].lower() in rotulos]


def atualizar(inscricoes, autor, escolhidas):
    """Tira o autor de todas as empresas e o coloca so nas escolhidas."""
    novo = {k: [u for u in v if u != autor] for k, v in inscricoes.items()}
    for chave in escolhidas:
        novo.setdefault(chave, []).append(autor)
    return {k: sorted(v) for k, v in novo.items() if v}


def main():
    autor = os.environ.get("AUTOR", "")
    if not USUARIO_VALIDO.match(autor):
        raise SystemExit(f"Usuario invalido: {autor!r}")
    with open(ARQ_EMPRESAS, encoding="utf-8") as f:
        empresas = json.load(f)
    try:
        with open(ARQ_INSCRICOES, encoding="utf-8") as f:
            inscricoes = json.load(f)
    except FileNotFoundError:
        inscricoes = {}

    escolhidas = empresas_marcadas(os.environ.get("ISSUE_BODY", ""), empresas)
    inscricoes = atualizar(inscricoes, autor, escolhidas)
    with open(ARQ_INSCRICOES, "w", encoding="utf-8") as f:
        json.dump(inscricoes, f, ensure_ascii=False, indent=2)
        f.write("\n")

    if escolhidas:
        nomes = ", ".join(empresas[c]["nome"] for c in escolhidas)
        msg = (f"Pronto, @{autor}! Você agora acompanha: **{nomes}**.\n\n"
               "A cada fato relevante dessas empresas, o alerta vai te mencionar e o GitHub te notifica. "
               "Para mudar, envie o formulário de novo.")
    else:
        msg = f"Pronto, @{autor}. Você não acompanha mais nenhuma empresa."
    with open(os.path.join(PASTA, "resposta.md"), "w", encoding="utf-8") as f:
        f.write(msg + "\n")
    print(msg)


if __name__ == "__main__":
    main()

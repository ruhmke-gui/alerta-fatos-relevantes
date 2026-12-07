# Alerta de fatos relevantes da B3

Trabalho de faculdade: um mecanismo gratuito que avisa o pequeno investidor sobre fatos relevantes
de empresas listadas na B3, a partir dos documentos públicos entregues à CVM.

> Alerta informativo, **não é recomendação de investimento**.

## Como funciona

```
Fonte (CVM, conjunto IPE)
   -> coleta dos documentos dos últimos 7 dias
   -> protocolo novo?            (não: descarta, já foi processado)
   -> empresa na watchlist?      (não: ignora)
   -> relevante pelas regras?    (não: arquiva sem alerta)
   -> alerta = Issue no GitHub   (quem dá "Watch" no repositório é notificado)
   -> registro no histórico (alertas.db)
```

- **Script, sem IA:** coleta, deduplicação, watchlist e regras de relevância (categoria "Fato Relevante"
  e palavras-chave como aquisição, fusão, dividendo e juros sobre capital).
- **Recorrência:** o GitHub Actions roda o script na nuvem todos os dias às **8h** (o que saiu desde o
  fechamento, antes da abertura às 10h) e às **18h** (fechamento). O computador pode estar desligado.
- **Notificação:** cada alerta vira uma Issue. Para receber, clique em **Watch** no repositório.
  Não há cadastro de e-mail nem senha: o GitHub usa uma chave temporária criada a cada execução.

## Como rodar

No GitHub: aba **Actions** -> "Alerta de fatos relevantes" -> **Run workflow**, escolhendo:
- `cvm`: dados reais da CVM;
- `simulacao`: 5 documentos fictícios (gera 2 alertas marcados como SIMULACAO).

No computador (Python 3.9+, só biblioteca padrão; mostra os alertas no terminal):

```
python alerta_fatos_relevantes.py --simulacao --reset
python alerta_fatos_relevantes.py --cvm-ano 2026 --dias 7
```

## Limites

- A base IPE da CVM é atualizada **semanalmente**; tempo quase real exigiria outra fonte (Empresas.NET).
- O horário do GitHub Actions pode atrasar alguns minutos.
- Relevância por regras fixas erra: assuntos sem palavra-chave passam batido.
- Próximo passo (fase 2): usar IA para resumir o PDF do documento e avaliar o impacto.

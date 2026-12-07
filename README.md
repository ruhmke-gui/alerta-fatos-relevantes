# Alerta de fatos relevantes da B3

Trabalho de faculdade: um mecanismo gratuito que avisa o pequeno investidor sobre fatos relevantes
de empresas listadas na B3, a partir dos documentos públicos entregues à CVM.

> Alerta informativo, **não é recomendação de investimento**.

## Como funciona

```
Fonte (CVM, conjunto IPE)
   -> coleta dos documentos dos últimos 7 dias
   -> protocolo novo?              (não: descarta, já foi processado)
   -> empresa acompanhada?         (Sanepar, Copel, MBRF; não: ignora)
   -> relevante pelas regras?      (não: arquiva sem alerta)
   -> IA lê o PDF e resume         (manchete, números, por que importa, atenção, datas)
   -> alerta = Issue no GitHub     (formato de boletim; menciona quem escolheu a empresa)
   -> registro no histórico (alertas.db)
```

- **Script, sem IA:** coleta, deduplicação, watchlist e regras de relevância (categoria "Fato Relevante"
  e palavras-chave como aquisição, fusão, dividendo e juros sobre capital).
- **Recorrência:** o GitHub Actions roda o script na nuvem todos os dias às **8h** (o que saiu desde o
  fechamento, antes da abertura às 10h) e às **18h** (fechamento). O computador pode estar desligado.
- **IA:** o texto do PDF vai para o **Google Gemini** (plano gratuito, com limite diário), que escreve
  um resumo para o investidor tomar decisão. A chave fica no secret `GEMINI_API_KEY` do repositório.
  Sem IA disponível, o alerta sai com o assunto. No plano gratuito o Google pode usar o conteúdo
  enviado para melhorar seus produtos; aqui só vão documentos públicos da CVM.
- **Formato do alerta:** a IA devolve os campos separados (JSON) e o script monta a Issue: título com
  a manchete, números-chave em destaque, "Por que importa", pontos de atenção, próximas datas e o link
  para o documento original. Sem IA, a Issue sai com o assunto do documento.
- **Escolha das empresas:** aba **Issues** -> **New issue** -> "Quero acompanhar empresas". Marque as
  empresas e envie: o robô registra em `inscricoes.json`, responde e fecha o pedido. Os próximos
  alertas daquela empresa mencionam você, e o GitHub te notifica. Empresas possíveis: `empresas.json`.
- **Sem senhas:** nada de e-mail ou chave pessoal; o GitHub usa uma chave temporária a cada execução.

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
- O resumo da IA pode errar: o alerta sempre traz o link para o documento original.
- Precisa de conta no GitHub para escolher empresas e ser notificado.

# Scripts do Aniture

Três scripts em Python que, juntos, pegam uma série do
[aniture-pt.com.br](https://aniture-pt.com.br) e baixam os episódios em MP4,
sempre na melhor qualidade disponível.

```
1. scrap_aniture.py            página da série  ->  lista de episódios (links.txt)
2. resolver_videos_aniture.py  links.txt        ->  URL real de cada vídeo (videos.json)
3. baixar_videos_aniture.py    videos.json      ->  arquivos MP4
```

## Uso rápido

O jeito mais simples é o `main.py`, que roda os 3 passos em sequência:

```
python scripts/aniture/main.py https://aniture-pt.com.br/animes-e-desenhos/os-simpsons/ -t 1
```

Ou rodando cada passo separado:

```
python scripts/aniture/scrap_aniture.py
python scripts/aniture/resolver_videos_aniture.py os-simpsons-links.txt -t 1
python scripts/aniture/baixar_videos_aniture.py os-simpsons-videos.json -t 1
```

Isso lista todos os episódios de Os Simpsons, resolve os vídeos da temporada 1
e baixa esses episódios para `output/os-simpsons/`.

## Instalação

Precisa do Python 3.10+ e do **Google Chrome** instalado.

```
python -m pip install playwright beautifulsoup4 requests
```

Não precisa rodar `playwright install`: os scripts usam o Chrome que já está
instalado no computador.

## Onde ficam os arquivos

Tudo vai para a pasta `output/`, dentro desta pasta. Ela está no `.gitignore`,
porque os links expiram e os vídeos são grandes.

```
scripts/aniture/
├── main.py                       # roda os 3 passos
├── scrap_aniture.py
├── resolver_videos_aniture.py
├── baixar_videos_aniture.py
└── output/
    ├── os-simpsons-episodios.json   # passo 1: episódios por temporada
    ├── os-simpsons-links.txt        # passo 1: links dos episódios (entrada do passo 2)
    ├── os-simpsons-videos.json      # passo 2: URLs dos vídeos (entrada do passo 3)
    ├── os-simpsons-videos.txt       # passo 2: só as URLs dos vídeos
    └── os-simpsons/                 # passo 3: os MP4 (01x01.mp4, 01x02.mp4, ...)
```

Nos passos 2 e 3, se você passar só o nome do arquivo (sem pasta), ele é
procurado em `output/`. Os exemplos deste README são rodados da raiz do
projeto; de outra pasta, ajuste o caminho do script. A saída vai sempre para
este `output/`.

---

## Tudo de uma vez: `main.py`

Recebe o link da série e a seleção, e roda os passos 1, 2 e 3 só para os
episódios escolhidos.

```
python scripts/aniture/main.py                                    # Os Simpsons, série inteira
python scripts/aniture/main.py <url-da-serie> -t 1
python scripts/aniture/main.py <url-da-serie> -t 2 -e 1-5
python scripts/aniture/main.py <url-da-serie> --ep 2x05,3x01-3x04
python scripts/aniture/main.py <url-da-serie> -t 1 -d C:/Videos/Simpsons
python scripts/aniture/main.py <url-da-serie> -t 38 --sem-lista   # usa a lista já salva
```

| Opção | O que faz |
|---|---|
| `url` | página da série. Padrão: Os Simpsons |
| `-t`, `-e`, `--ep` | escolhe temporadas e episódios (veja [Seleção](#seleção-de-temporadas-e-episódios)). Sem nada = série inteira |
| `-d`, `--destino` | pasta dos MP4. Padrão: `output/<slug>/` |
| `--workers` | downloads ao mesmo tempo no passo 3. Padrão: 3 |
| `--sem-lista` | pula o passo 1 e usa o `<slug>-links.txt` já salvo |
| `--sem-download` | para depois do passo 2 (só resolve as URLs) |

- A seleção é conferida antes de abrir o navegador: um erro de digitação
  aparece na hora.
- Se um passo falhar, o `main` para e avisa. Rodar de novo com os mesmos
  argumentos continua de onde parou: páginas já abertas, vídeos já baixados e
  downloads pela metade são aproveitados.

## Passo 1: `scrap_aniture.py`

Abre a página da série e pega o link de todos os episódios de todas as
temporadas. Todas as temporadas ficam na mesma página, então é uma visita só.

```
python scripts/aniture/scrap_aniture.py
python scripts/aniture/scrap_aniture.py https://aniture-pt.com.br/animes-e-desenhos/os-simpsons/
```

| Opção | O que faz |
|---|---|
| `url` | página da série. Padrão: Os Simpsons. Deve funcionar com outras séries do site |
| `-o`, `--saida` | onde salvar o JSON. Padrão: `output/<slug>-episodios.json` |
| `--txt` | onde salvar a lista de links. Padrão: `output/<slug>-links.txt` |

O `<slug>` é o final da URL (ex.: `os-simpsons`).

**Saída:** `<slug>-episodios.json` (temporada, episódio, título, link, data e
miniatura) e `<slug>-links.txt` (um link por linha).

## Passo 2: `resolver_videos_aniture.py`

Para cada episódio, descobre a URL real do vídeo:

1. **Com navegador:** abre a página do episódio no Chrome e lê o endereço do
   player do Blogger (`blogger.com/video.g?token=...`).
2. **Sem navegador:** abre a página do Blogger e tira os links diretos do MP4
   no `googlevideo.com`, escolhendo a melhor qualidade (hoje, 720p).

```
python scripts/aniture/resolver_videos_aniture.py os-simpsons-links.txt              # todos
python scripts/aniture/resolver_videos_aniture.py os-simpsons-links.txt -t 1
python scripts/aniture/resolver_videos_aniture.py os-simpsons-links.txt -t 2 -e 1-5
python scripts/aniture/resolver_videos_aniture.py os-simpsons-links.txt --ep 2x05,3x01-3x04
python scripts/aniture/resolver_videos_aniture.py os-simpsons-links.txt --so-embeds  # só a parte 1
```

| Opção | O que faz |
|---|---|
| `links` | o `<slug>-links.txt` do passo 1 |
| `-t`, `-e`, `--ep` | escolhe temporadas e episódios (veja [Seleção](#seleção-de-temporadas-e-episódios)) |
| `-o`, `--saida` | JSON de saída. Padrão: `output/<nome>-videos.json` |
| `--txt` | lista de URLs dos vídeos. Padrão: `output/<nome>-videos.txt` |
| `--so-embeds` | faz só a parte 1 (endereço do player) |
| `--refazer-embeds` | abre de novo as páginas selecionadas, ignorando o que já está salvo |
| `--workers` | quantas páginas do Blogger abrir ao mesmo tempo. Padrão: 8 |
| `--user-agent` | User-Agent usado para resolver os links |

**Cache e execuções seguidas:**

- O endereço do player do Blogger não expira e fica salvo no JSON. Ao rodar de
  novo, a parte 1 (a lenta, com navegador) é pulada para quem já tem, e só a
  parte 2 é refeita. Isso leva segundos.
- O `<nome>-videos.json` **acumula**: cada execução adiciona ou atualiza só os
  episódios escolhidos e mantém os anteriores.
- O `<nome>-videos.txt` traz **só os episódios da última execução**, para nunca
  misturar links já expirados.
- Dá para interromper com Ctrl+C: o progresso da parte 1 é salvo.

## Passo 3: `baixar_videos_aniture.py`

Baixa os MP4 a partir do `<nome>-videos.json`.

```
python scripts/aniture/baixar_videos_aniture.py os-simpsons-videos.json              # todos
python scripts/aniture/baixar_videos_aniture.py os-simpsons-videos.json -t 1
python scripts/aniture/baixar_videos_aniture.py os-simpsons-videos.json --ep 2x05,3x01-3x04
python scripts/aniture/baixar_videos_aniture.py os-simpsons-videos.json -d C:/Videos/Simpsons
python scripts/aniture/baixar_videos_aniture.py os-simpsons-videos.json --workers 1  # mostra o progresso em %
```

| Opção | O que faz |
|---|---|
| `videos_json` | o `<nome>-videos.json` do passo 2 |
| `-t`, `-e`, `--ep` | escolhe temporadas e episódios (veja [Seleção](#seleção-de-temporadas-e-episódios)) |
| `-d`, `--destino` | pasta dos MP4. Padrão: `output/<nome>/` |
| `--workers` | downloads ao mesmo tempo. Padrão: 3. Com `1`, mostra o progresso em % |

- Salva como `SSxEE.mp4` (ex.: `01x05.mp4`), o mesmo padrão da pasta `videos/`
  do app.
- **Nunca sobrescreve** um vídeo que já existe: ele é pulado.
- **Continua de onde parou:** um download interrompido fica como `.part` e é
  retomado na próxima vez.
- **Links expirados:** se o link do JSON expirou ou foi recusado, o script pega
  um novo pelo player do Blogger, sem navegador, e salva no JSON.
- Baixa em pedaços de 10 MB. Assim fica bem mais rápido, porque o Google limita
  um download contínuo a cerca de 300 KB/s. Nos testes, a velocidade ficou entre
  7 e 17 MB/s.
- Só baixa episódios que já passaram pelo passo 2. Se faltar algum, rode o
  passo 2 com a mesma seleção antes.

---

## Seleção de temporadas e episódios

Os passos 2 e 3 aceitam as mesmas opções. Sem nenhuma, processam tudo.

| Exemplo | Seleciona |
|---|---|
| `-t 1` | a temporada 1 inteira |
| `-t 1,3,5-7` | as temporadas 1, 3, 5, 6 e 7 |
| `-t 2 -e 1-5` | os episódios 1 a 5 da temporada 2 |
| `-e 1` | o episódio 1 de todas as temporadas |
| `--ep 2x05` | só o 2x05 |
| `--ep 2x05,3x01-3x04` | o 2x05 e do 3x01 ao 3x04 (`3x01-04` também funciona) |
| `-t 1 --ep 38x04` | a temporada 1 inteira e mais o 38x04 |

`-t` e `-e` funcionam juntos como filtro; `--ep` soma episódios ao resultado.

## Exemplos de fluxo

**Uma temporada, com o `main`:**
```
python scripts/aniture/main.py https://aniture-pt.com.br/animes-e-desenhos/os-simpsons/ -t 1
```

**Uma temporada, passo a passo:**
```
python scripts/aniture/scrap_aniture.py
python scripts/aniture/resolver_videos_aniture.py os-simpsons-links.txt -t 1
python scripts/aniture/baixar_videos_aniture.py os-simpsons-videos.json -t 1
```

**A série inteira, aos poucos:** rode o passo 2 sem filtro uma vez (abre as 786
páginas, leva um tempo) e depois baixe por temporada quando quiser. O passo 3
renova sozinho os links que já tiverem expirado.
```
python scripts/aniture/resolver_videos_aniture.py os-simpsons-links.txt --so-embeds
python scripts/aniture/baixar_videos_aniture.py os-simpsons-videos.json -t 1-5
python scripts/aniture/baixar_videos_aniture.py os-simpsons-videos.json -t 6-10
```

**Episódios novos:** quando sair episódio novo, rode o passo 1 de novo para
atualizar a lista e resolva só os novos.
```
python scripts/aniture/scrap_aniture.py
python scripts/aniture/resolver_videos_aniture.py os-simpsons-links.txt -t 38
python scripts/aniture/baixar_videos_aniture.py os-simpsons-videos.json -t 38
```

---

## Detalhes importantes

### Cloudflare e a janela do Chrome

O site fica atrás do Cloudflare: `requests` e `curl` comuns recebem 403. Por
isso os passos 1 e 2 abrem o **Chrome de verdade, com a janela visível**, que
passa pela verificação "Just a moment..." sozinho em alguns segundos. Não feche
a janela enquanto o script roda. O modo sem janela (headless) costuma ser
barrado.

Os scripts guardam um perfil do Chrome na pasta temporária
(`%TEMP%\aniture-chrome-profile`), para as próximas execuções passarem mais
rápido.

### Os links de vídeo expiram

Os links diretos do `googlevideo.com`:

- **expiram em cerca de 8 horas** (campo `expira_em` no JSON);
- **só funcionam do mesmo IP e com o mesmo User-Agent** usados para resolver.
  Com outro User-Agent, o servidor responde 403.

Por isso eles servem para baixar logo em seguida, mas **não para colocar no
catálogo do app**: na TV, o IP e o User-Agent são outros, e o link para de
funcionar em poucas horas. O que não expira é o endereço do player do Blogger
(`embeds` no JSON).

### Qualidade

Os scripts sempre escolhem a maior resolução disponível entre todos os players
do episódio. No Blogger, hoje isso é **720p** (960×720, já que a série é 4:3).
Se algum episódio tiver 1080p, ele é escolhido.

Alguns episódios (temporada 38) também têm um player "Full-HD" em outro site
(byselapuix/bxpway). Esse player exige captcha, verificação do aparelho e
criptografia para liberar o vídeo, então não é usado. O endereço dele fica
salvo em `embeds` no JSON, mas ele é ignorado.

### Espaço em disco

Cada episódio em 720p tem por volta de 215 MB. A série inteira (786 episódios)
dá cerca de **170 GB**.

## Formato do `<nome>-videos.json`

```json
{
  "gerado_em": "2026-12-16T23:14:32-03:00",
  "user_agent": "Mozilla/5.0 ...",
  "aviso": "Links do googlevideo expiram ...",
  "episodios": [
    {
      "url": "https://aniture-pt.com.br/episodios/os-simpsons-1x01-dublado-online/",
      "temporada": 1,
      "episodio": 1,
      "embeds": [
        { "opcao": "HD", "embed": "https://www.blogger.com/video.g?token=..." }
      ],
      "videos": {
        "720p": "https://rr1---sn-....googlevideo.com/videoplayback?...",
        "360p": "https://rr1---sn-....googlevideo.com/videoplayback?..."
      },
      "video_url": "https://rr1---sn-....googlevideo.com/videoplayback?...",
      "qualidade": "720p",
      "expira_em": "2026-12-17T07:14:32+00:00"
    }
  ]
}
```

Se algo der errado com um episódio, ele ganha um campo `erro` explicando o
motivo, e os scripts listam esses episódios no final.

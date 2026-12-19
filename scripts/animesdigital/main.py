"""
Baixa uma série (uma temporada por página) do animesdigital.org.

Passos:
  1. Lista os episódios da página da série (segue a paginação /page/N/).
  2. Abre cada episódio e lê o "Player 2", que aponta para um post do Blogger
     com todos os vídeos da temporada; o número no link diz qual é o vídeo.
     Daí sai o player do Blogger (https://www.blogger.com/video.g?token=...)
     e o link direto do MP4 no googlevideo.com.
  3. Baixa os MP4 com o baixar_videos_aniture.py (mesmo formato de JSON),
     que continua downloads interrompidos e renova links expirados sozinho.

O site não usa Cloudflare: tudo roda com requests, sem navegador.
O "Player FHD" (api.anivideo.net) bloqueia acesso fora do navegador e é ignorado,
por isso a qualidade costuma ser 360p.

Dependências:
    python -m pip install requests beautifulsoup4

Uso:
    python scripts/animesdigital/main.py <url-da-serie>
    python scripts/animesdigital/main.py https://animesdigital.org/anime/a/as-terriveis-aventuras-de-billy-e-mandy-5a-temporada
    python scripts/animesdigital/main.py <url> -e 1-5          # só alguns episódios
    python scripts/animesdigital/main.py <url> -s 5            # força o número da temporada
    python scripts/animesdigital/main.py <url> --sem-download  # só lista e resolve

O número da temporada vem do link (...-5a-temporada -> 5; sem isso, 1).
Temporadas diferentes da mesma série vão para a mesma pasta e o mesmo JSON.

Saída (em scripts/animesdigital/output/):
    <serie>-episodios.json   episódios listados no site
    <serie>-videos.json      players e links dos vídeos (também serve de cache)
    <serie>/SSxEE.mp4        os vídeos
"""

from __future__ import annotations

import argparse
import base64
import codecs
import html as htmlmod
import json
import re
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime
from pathlib import Path
from urllib.parse import urljoin, urlparse

import requests
from bs4 import BeautifulSoup

PASTA = Path(__file__).resolve().parent
PASTA_OUTPUT = PASTA / "output"
PASTA_ANITURE = PASTA.parent / "aniture"

sys.path.insert(0, str(PASTA_ANITURE))
import resolver_videos_aniture as rv  # noqa: E402  (resolve o Blogger e escolhe a melhor qualidade)

RE_BLOGGER = re.compile(r"""src=["'](https://www\.blogger\.com/video\.g\?token=[^"']+)["']""")
RE_PLAYER_POST = re.compile(r"https://animesdigital\.org/([A-Za-z0-9+/=_-]{20,})/(\d+)/bg\.mp4")
RE_PLAYER_FHD = re.compile(r"https://animesdigital\.org/([A-Za-z0-9+/=_-]{40,}/[^/\"?]+/\d+)/bg\.mp4")


def log(msg: str) -> None:
    print(msg, file=sys.stderr, flush=True)


def _get(session: requests.Session, url: str, tentativas: int = 4) -> requests.Response:
    for i in range(1, tentativas + 1):
        try:
            r = session.get(url, timeout=30)
            if r.status_code < 500 or i == tentativas:
                return r
        except requests.RequestException:
            if i == tentativas:
                raise
        time.sleep(3 * i)
    raise RuntimeError("inalcançável")


def _slug_serie(url: str) -> tuple[str, int]:
    """'.../as-terriveis-aventuras-de-billy-e-mandy-5a-temporada' -> ('as-terriveis-...-mandy', 5)"""
    slug = urlparse(url).path.rstrip("/").split("/")[-1]
    m = re.search(r"-(\d+)(?:a|ª)?-temporada$", slug)
    if m:
        return slug[: m.start()], int(m.group(1))
    return slug, 1


# --------------------------------------------------------------------------
# Passo 1: lista de episódios
# --------------------------------------------------------------------------

def listar_episodios(session: requests.Session, url_serie: str) -> tuple[str, list[dict]]:
    vistos: dict[str, dict] = {}
    titulo_serie = ""
    base = url_serie.split("?")[0].rstrip("/") + "/"
    n = 1
    while True:
        # algumas séries dão 404 em /page/N/ (link da paginação); ?paged=N funciona sempre
        r = _get(session, base if n == 1 else f"{base}?paged={n}")
        if n > 1 and r.status_code == 404:
            break
        r.raise_for_status()
        soup = BeautifulSoup(r.text, "html.parser")
        if not titulo_serie and soup.title:
            titulo_serie = soup.title.get_text(strip=True).split(" - ")[0]
        novos = 0
        for a in soup.select(".item_ep a[href*='/video/']"):
            url = a["href"]
            if url in vistos:
                continue
            titulo = a.select_one(".title_anime")
            titulo = titulo.get_text(" ", strip=True) if titulo else ""
            nums = re.findall(r"\d+", titulo)
            vistos[url] = {"url": url, "titulo": titulo, "numero": int(nums[-1]) if nums else None}
            novos += 1
        if not novos or not soup.select_one(".content-pagination li.next a"):
            break
        n += 1
    eps = sorted(vistos.values(), key=lambda e: (e["numero"] is None, e["numero"] or 0))
    return titulo_serie, eps


def _id_video(url: str) -> int:
    m = re.search(r"/video/a/(\d+)", url)
    return int(m.group(1)) if m else 0


def separar_temporadas(eps: list[dict], primeira: int) -> list[dict]:
    """Quando a página mistura temporadas (o mesmo número aparece várias vezes), separa-as
    pela ordem de publicação: os IDs vêm em blocos, um por temporada. Devolve os episódios
    com a chave "temporada"."""
    contagem: dict[int, int] = {}
    for e in eps:
        contagem[e["numero"]] = contagem.get(e["numero"], 0) + 1
    if max(contagem.values(), default=1) <= 1:
        return [dict(e, temporada=primeira) for e in eps]
    blocos: list[list[dict]] = [[]]
    for e in sorted(eps, key=lambda e: _id_video(e["url"])):
        if any(x["numero"] == e["numero"] for x in blocos[-1]):
            blocos.append([])
        blocos[-1].append(e)
    log(f"Aviso: a página mistura {len(blocos)} temporadas (números repetidos). Separei pela ordem de "
        f"publicação no site, a partir da temporada {primeira}; confira se a ordem está certa.")
    return [dict(e, temporada=primeira + i) for i, bloco in enumerate(blocos) for e in bloco]


# --------------------------------------------------------------------------
# Passo 2: página do episódio -> player do Blogger
# --------------------------------------------------------------------------

class Blogger:
    """Guarda os players de cada post do Blogger (um post serve a temporada toda)."""

    def __init__(self, session: requests.Session):
        self.session = session
        self.cache: dict[str, list[str]] = {}

    def players(self, post: str) -> list[str]:
        if post not in self.cache:
            r = _get(self.session, post)
            r.raise_for_status()
            self.cache[post] = [htmlmod.unescape(s) for s in RE_BLOGGER.findall(r.text)]
        return self.cache[post]


def embeds_do_episodio(session: requests.Session, blogger: Blogger, url: str) -> list[dict]:
    r = _get(session, url)
    r.raise_for_status()
    embeds: list[dict] = []
    for m in RE_PLAYER_POST.finditer(r.text):
        b64, idx = m.group(1), int(m.group(2))
        try:
            post = base64.b64decode(b64 + "=" * (-len(b64) % 4)).decode("utf-8")
        except Exception:
            continue
        if not post.startswith("http"):
            continue
        lista = blogger.players(post)
        if idx < len(lista):
            emb = {"opcao": "Player 2", "embed": lista[idx], "post": post, "indice": idx}
            if emb not in embeds:
                embeds.append(emb)
    for m in RE_PLAYER_FHD.finditer(r.text):
        # "Player FHD": .../<token do Blogger em base64 + ROT13>/<marca>/<n>/bg.mp4
        caminho = m.group(1)
        if caminho.count("/") < 2:
            continue
        cod = codecs.decode(caminho.rsplit("/", 2)[0], "rot13")
        try:
            token = base64.b64decode(cod + "=" * (-len(cod) % 4)).decode("ascii")
        except Exception:
            continue
        if re.fullmatch(r"AD6[\w-]+", token):
            src = f"https://www.blogger.com/video.g?token={token}"
            if all(e["embed"] != src for e in embeds):
                embeds.append({"opcao": "Player FHD", "embed": src})
    for src in RE_BLOGGER.findall(r.text):  # player do Blogger direto na página
        src = htmlmod.unescape(src)
        if all(e["embed"] != src for e in embeds):
            embeds.append({"opcao": "Blogger", "embed": src})
    return embeds


# --------------------------------------------------------------------------

def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("url", help="URL da série/temporada no animesdigital.org")
    ap.add_argument("-s", "--temporada", type=int, help="número da temporada (padrão: lido do link, senão 1)")
    ap.add_argument("-e", "--episodios", type=rv._parse_numeros, help="episódios, ex.: 1-5,10")
    ap.add_argument("-d", "--destino", help="pasta dos MP4. Padrão: scripts/animesdigital/output/<serie>/")
    ap.add_argument("--workers", type=int, default=3, help="downloads simultâneos. Padrão: 3")
    ap.add_argument("--refazer", action="store_true", help="ignora o cache e reabre as páginas dos episódios")
    ap.add_argument("--sem-download", action="store_true", help="para depois de resolver os vídeos")
    args = ap.parse_args()

    nome, temporada = _slug_serie(args.url)
    if args.temporada:
        temporada = args.temporada
    PASTA_OUTPUT.mkdir(parents=True, exist_ok=True)
    arq_eps = PASTA_OUTPUT / f"{nome}-episodios.json"
    arq_videos = PASTA_OUTPUT / f"{nome}-videos.json"

    session = requests.Session()
    session.headers["User-Agent"] = rv.USER_AGENT_PADRAO

    log(f"Série: {nome}  |  a partir da temporada {temporada}")
    log("=" * 70 + "\nPasso 1/3: listando episódios\n" + "=" * 70)
    titulo, eps = listar_episodios(session, args.url)
    if not eps:
        log("Nenhum episódio encontrado na página.")
        return 1
    sem_numero = [e for e in eps if e["numero"] is None]
    eps = [e for e in eps if e["numero"] is not None]
    log(f"{titulo}: {len(eps)} episódios")
    for e in sem_numero:
        log(f"  aviso: sem número no título, ignorado: {e['titulo']!r} {e['url']}")
    eps = separar_temporadas(eps, temporada)
    temporadas = sorted({e["temporada"] for e in eps})
    for t in temporadas:
        nums = sorted(e["numero"] for e in eps if e["temporada"] == t)
        log(f"  Temporada {t}: {len(nums)} episódios ({nums[0]}-{nums[-1]})")

    # guarda a lista junto das outras temporadas já listadas
    dados_eps = json.loads(arq_eps.read_text(encoding="utf-8")) if arq_eps.exists() else {"temporadas": []}
    dados_eps["temporadas"] = [t for t in dados_eps["temporadas"] if t["temporada"] not in temporadas]
    for t in temporadas:
        dados_eps["temporadas"].append({"temporada": t, "url": args.url, "titulo": titulo, "episodios": [
            {"temporada": t, "episodio": e["numero"], "titulo": e["titulo"], "url": e["url"]}
            for e in sorted(eps, key=lambda e: e["numero"]) if e["temporada"] == t]})
    dados_eps["temporadas"].sort(key=lambda t: t["temporada"])
    arq_eps.write_text(json.dumps(dados_eps, ensure_ascii=False, indent=2), encoding="utf-8")
    log(f"Lista salva em {arq_eps}")

    if args.episodios:
        eps = [e for e in eps if e["numero"] in args.episodios]
        log(f"Selecionados {len(eps)} episódio(s).")
        if not eps:
            return 1

    log("\n" + "=" * 70 + "\nPasso 2/3: resolvendo vídeos\n" + "=" * 70)
    cache: dict[str, dict] = {}
    if arq_videos.exists():
        for it in json.loads(arq_videos.read_text(encoding="utf-8")).get("episodios", []):
            cache[it["url"]] = it

    blogger = Blogger(session)
    itens = []
    for e in eps:
        it = cache.setdefault(e["url"], {"url": e["url"]})
        it.update(temporada=e["temporada"], episodio=e["numero"], titulo=e["titulo"])
        itens.append(it)

    def tarefa(it: dict) -> dict:
        if args.refazer or not it.get("embeds"):
            for k in ("embeds", "videos", "video_url", "qualidade", "expira_em", "erro"):
                it.pop(k, None)
            try:
                it["embeds"] = embeds_do_episodio(session, blogger, it["url"])
            except Exception as ex:
                it["erro"] = f"página do episódio: {ex.__class__.__name__}: {ex}"
                return it
            if not it["embeds"]:
                it["erro"] = "nenhum player do Blogger na página"
                return it
        todos: dict[str, str] = {}
        for emb in it["embeds"]:
            try:
                for q, u in rv.resolver_blogger(session, emb["embed"]).items():
                    todos.setdefault(q, u)
            except Exception as ex:
                it["erro"] = f"Blogger: {ex.__class__.__name__}: {ex}"
        if todos:
            q, u = rv._melhor(todos)
            it.update(videos=dict(sorted(todos.items(), key=lambda kv: -rv._altura(kv[0]))),
                      video_url=u, qualidade=q, expira_em=rv._expira_em(u))
            it.pop("erro", None)
        elif not it.get("erro"):
            it["erro"] = "vídeo indisponível no Blogger (sem streams)"
        return it

    # o primeiro episódio carrega o post do Blogger no cache; os outros reaproveitam
    with ThreadPoolExecutor(max_workers=4) as ex:
        futs = [ex.submit(tarefa, it) for it in itens]
        for i, fut in enumerate(as_completed(futs), 1):
            it = fut.result()
            log(f"  [{i}/{len(itens)}] {it['temporada']:02d}x{it['episodio']:02d}: "
                f"{it.get('qualidade') or 'ERRO: ' + str(it.get('erro'))}")

    todos_itens = sorted(cache.values(), key=lambda i: (i.get("temporada") or 0, i.get("episodio") or 0))
    arq_videos.write_text(json.dumps({
        "gerado_em": datetime.now().astimezone().isoformat(timespec="seconds"),
        "user_agent": rv.USER_AGENT_PADRAO,
        "aviso": "Links do googlevideo expiram (expira_em) e só funcionam no mesmo IP e com o mesmo User-Agent.",
        "episodios": todos_itens,
    }, ensure_ascii=False, indent=2), encoding="utf-8")

    ok = [i for i in itens if i.get("video_url")]
    log(f"\n{len(ok)}/{len(itens)} vídeos resolvidos -> {arq_videos}")
    for i in itens:
        if not i.get("video_url"):
            log(f"  {i['temporada']:02d}x{i['episodio']:02d}: {i.get('erro')}")
    if args.sem_download or not ok:
        return 0 if ok else 1

    log("\n" + "=" * 70 + "\nPasso 3/3: baixando vídeos\n" + "=" * 70)
    destino = Path(args.destino) if args.destino else PASTA_OUTPUT / nome
    eps_sel = ",".join(f"{i['temporada']}x{i['episodio']}" for i in ok)
    cmd = [sys.executable, str(PASTA_ANITURE / "baixar_videos_aniture.py"), str(arq_videos),
           "-d", str(destino), "--ep", eps_sel, "--workers", str(args.workers)]
    return subprocess.call(cmd)


if __name__ == "__main__":
    sys.exit(main())

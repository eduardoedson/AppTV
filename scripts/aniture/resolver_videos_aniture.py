"""
Passo 2: pega o links.txt gerado pelo scrap_aniture.py e descobre a URL real
do vídeo (MP4 no googlevideo.com) de cada episódio.

Como funciona:
  1. (navegador) Abre cada página de episódio no Chrome real via Playwright,
     porque o site fica atrás do Cloudflare, e lê a URL do player embutido
     (Blogger: https://www.blogger.com/video.g?token=...). Se o iframe não
     estiver no HTML, pede pela API do tema (/wp-json/dooplayer/v2/...).
  2. (requests, sem navegador) Abre a página do Blogger e extrai os links
     diretos do MP4 (itag 18 = 360p, itag 22 = 720p, ...).

IMPORTANTE sobre os links do googlevideo:
  - EXPIRAM em algumas horas (campo "expira_em").
  - Só funcionam a partir do MESMO IP e com o MESMO User-Agent usados para
    resolver (parâmetros ip= e eaua= assinados na URL). Outro UA -> 403.
  Por isso o passo 1 (URL do Blogger, que não expira) fica salvo no JSON e
  pode ser reaproveitado: rodar de novo só refaz o passo 2, sem navegador.

Dependências:
    python -m pip install playwright beautifulsoup4 requests

Sempre escolhe a MELHOR qualidade disponível entre todos os players do episódio
(players de hosts com captcha/criptografia, como o "Full-HD", são ignorados).

Uso:
    python scripts/aniture/resolver_videos_aniture.py os-simpsons-links.txt
    python scripts/aniture/resolver_videos_aniture.py os-simpsons-links.txt --so-embeds   # só passo 1

Selecionar temporadas/episódios (sem filtro = todos):
    -t 1                 temporada 1 inteira
    -t 1,3,5-7           temporadas 1, 3, 5, 6 e 7
    -t 2 -e 1-5          episódios 1 a 5 da temporada 2
    -e 1                 episódio 1 de todas as temporadas
    --ep 2x05,3x01-3x04  episódios específicos (soma com -t/-e)

    Um nome de arquivo sem pasta é procurado em scripts/aniture/output/.

Saída (em scripts/aniture/output/):
    <nome>-videos.json   dados completos (também serve de cache)
    <nome>-videos.txt    só as URLs dos vídeos, uma por linha
"""

from __future__ import annotations

import argparse
import html as htmlmod
import json
import re
import sys
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import parse_qs, urlparse

import requests
from bs4 import BeautifulSoup

USER_AGENT_PADRAO = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/140.0 Safari/537.36"
)

PASTA_OUTPUT = Path(__file__).resolve().parent / "output"

# itags de MP4 progressivo do Google Video
QUALIDADE_POR_ITAG = {18: "360p", 59: "480p", 22: "720p", 37: "1080p", 38: "3072p"}


def _altura(qualidade: str) -> int:
    m = re.match(r"(\d+)p$", qualidade)
    return int(m.group(1)) if m else 0


# --------------------------------------------------------------------------
# Passo 1: página do episódio -> URL do player (embed)
# --------------------------------------------------------------------------

def _bloquear_recursos(route):
    req = route.request
    host = urlparse(req.url).hostname or ""
    if req.resource_type in ("image", "media", "font", "stylesheet"):
        return route.abort()
    # deixa passar o próprio site e o Cloudflare; corta anúncios, iframes do player etc.
    if not (host.endswith("aniture-pt.com.br") or "cloudflare" in host):
        return route.abort()
    return route.continue_()


def _embeds_do_html(html: str) -> tuple[list[dict], list[dict]]:
    """Retorna (embeds encontrados, opções de player sem iframe no HTML)."""
    soup = BeautifulSoup(html, "html.parser")
    embeds, faltando = [], []
    for opt in soup.select(".dooplay_player_option"):
        nume = opt.get("data-nume")
        if not nume or nume == "trailer":
            continue
        nome = opt.get_text(" ", strip=True) or f"opção {nume}"
        box = soup.select_one(f"#source-player-{nume}")
        iframe = box.select_one("iframe") if box else None
        src = iframe and (iframe.get("data-src") or iframe.get("src"))
        if src and src.startswith("http"):
            embeds.append({"opcao": nome, "embed": src})
        else:
            faltando.append({"opcao": nome, "post": opt.get("data-post"), "type": opt.get("data-type"), "nume": nume})

    if not embeds and not faltando:  # layout diferente: pega qualquer iframe de player conhecido
        for iframe in soup.find_all("iframe"):
            src = iframe.get("data-src") or iframe.get("src") or ""
            if "blogger.com/video" in src:
                embeds.append({"opcao": "iframe", "embed": src})
    return embeds, faltando


JS_API = """async ({post, type, nume}) => {
  const r = await fetch(`/wp-json/dooplayer/v2/${post}/${type}/${nume}`, {credentials: 'include'});
  if (!r.ok) return null;
  const j = await r.json();
  return j && j.embed_url ? j.embed_url : null;
}"""


def coletar_embeds(urls: list[str], cache: dict[str, dict], timeout_s: int = 60, pausa_s: float = 3) -> None:
    """Preenche cache[url]['embeds'] para as URLs que ainda não têm."""
    pendentes = [u for u in urls if not cache.get(u, {}).get("embeds")]
    if not pendentes:
        print("Passo 1: todas as URLs de player já estão no cache.", file=sys.stderr)
        return

    from playwright.sync_api import sync_playwright

    perfil = Path(tempfile.gettempdir()) / "aniture-chrome-profile"
    print(f"Passo 1: abrindo {len(pendentes)} páginas de episódio no Chrome...", file=sys.stderr)
    with sync_playwright() as p:
        ctx = p.chromium.launch_persistent_context(
            str(perfil),
            channel="chrome",
            headless=False,  # headless costuma ser barrado pelo Cloudflare
            args=["--disable-blink-features=AutomationControlled"],
            ignore_default_args=["--enable-automation"],
        )
        try:
            ctx.route("**/*", _bloquear_recursos)
            page = ctx.pages[0] if ctx.pages else ctx.new_page()
            for i, url in enumerate(pendentes, 1):
                item = cache.setdefault(url, {"url": url})
                if i > 1 and pausa_s > 0:
                    time.sleep(pausa_s)  # não sobrecarregar o servidor do site (dá erro 522 quando sobrecarregado)
                try:
                    # o site às vezes responde com erro HTTP (limite de acessos/Cloudflare): espera e tenta de novo
                    for tentativa, espera in enumerate((5, 15, 30, None), 1):
                        try:
                            page.goto(url, wait_until="domcontentloaded", timeout=timeout_s * 1000)
                            # se cair no desafio do Cloudflare, espera o player aparecer
                            page.wait_for_selector(
                                ".dooplay_player_option, iframe.metaframe, iframe[src*='blogger.com/video']",
                                timeout=timeout_s * 1000,
                            )
                            break
                        except Exception as e:
                            if espera is None:
                                raise
                            print(f"  [{i}/{len(pendentes)}] {_rotulo(url)}: falhou ({str(e).splitlines()[0][:80]}),"
                                  f" tentando de novo em {espera}s...", file=sys.stderr)
                            time.sleep(espera)
                    embeds, faltando = _embeds_do_html(page.content())
                    for f in faltando:
                        emb = page.evaluate(JS_API, f)
                        if emb:
                            embeds.append({"opcao": f["opcao"], "embed": emb})
                    item["embeds"] = embeds
                    item.pop("erro", None)
                    if not embeds:
                        item["erro"] = "nenhum player encontrado na página"
                except Exception as e:
                    item["erro"] = f"passo 1: {e.__class__.__name__}: {str(e).splitlines()[0][:200]}"
                status = item.get("erro") or f"{len(item.get('embeds', []))} player(s)"
                print(f"  [{i}/{len(pendentes)}] {_rotulo(url)}: {status}", file=sys.stderr)
        finally:
            ctx.close()


# --------------------------------------------------------------------------
# Passo 2: embed do Blogger -> links diretos do MP4
# --------------------------------------------------------------------------

_RE_STREAM = re.compile(r'\\"itag\\":(\d+),\\"url\\":\\"(.*?)\\"')


def resolver_blogger(session: requests.Session, embed: str) -> dict[str, str]:
    r = session.get(embed, timeout=30)
    r.raise_for_status()
    texto = htmlmod.unescape(r.text)
    videos: dict[str, str] = {}
    for m in _RE_STREAM.finditer(texto):
        itag = int(m.group(1))
        # a URL vem como string JSON escapada duas vezes (\\u0026 etc.)
        url = json.loads('"' + m.group(2).replace("\\\\", "\\") + '"')
        qual = QUALIDADE_POR_ITAG.get(itag, f"itag{itag}")
        videos.setdefault(qual, url)
    return videos


def _expira_em(url: str) -> str | None:
    exp = parse_qs(urlparse(url).query).get("expire")
    if not exp:
        return None
    return datetime.fromtimestamp(int(exp[0]), tz=timezone.utc).astimezone().isoformat(timespec="seconds")


def _melhor(videos: dict[str, str]) -> tuple[str | None, str | None]:
    if not videos:
        return None, None
    q = max(videos, key=_altura)
    return q, videos[q]


def resolver_videos(itens: list[dict], user_agent: str, workers: int) -> None:
    session = requests.Session()
    session.headers["User-Agent"] = user_agent
    alvo = [it for it in itens if it.get("embeds")]
    print(f"\nPasso 2: resolvendo {len(alvo)} players do Blogger...", file=sys.stderr)

    def tarefa(item: dict) -> dict:
        for k in ("videos", "video_url", "qualidade", "expira_em"):
            item.pop(k, None)
        erros = []
        todos: dict[str, str] = {}
        for emb in item["embeds"]:  # olha TODOS os players e fica com a melhor qualidade
            if "blogger.com/video" not in emb["embed"]:
                erros.append(f"player não suportado: {emb['embed']}")
                continue
            try:
                videos = resolver_blogger(session, emb["embed"])
            except Exception as e:
                erros.append(f"passo 2: {e.__class__.__name__}: {e}")
                continue
            if not videos:
                erros.append("vídeo indisponível no Blogger (sem streams)")
            for q, url in videos.items():
                todos.setdefault(q, url)
        if todos:
            q, url = _melhor(todos)
            videos_ord = dict(sorted(todos.items(), key=lambda kv: -_altura(kv[0])))
            item.update(videos=videos_ord, video_url=url, qualidade=q, expira_em=_expira_em(url))
            item.pop("erro", None)
            return item
        item["erro"] = "; ".join(erros) or "sem player"
        return item

    with ThreadPoolExecutor(max_workers=workers) as ex:
        futs = [ex.submit(tarefa, it) for it in alvo]
        for i, fut in enumerate(as_completed(futs), 1):
            it = fut.result()
            status = it.get("qualidade") or f"ERRO: {it.get('erro')}"
            print(f"  [{i}/{len(alvo)}] {_rotulo(it['url'])}: {status}", file=sys.stderr)


# --------------------------------------------------------------------------

def _rotulo(url: str) -> str:
    return urlparse(url).path.rstrip("/").split("/")[-1]


# url -> (temporada, episódio) lidos do <nome>-episodios.json do passo 1, que vêm da página da série
_NUMEROS: dict[str, tuple[int, int]] = {}


def _carregar_numeros(arquivo: Path) -> None:
    if not arquivo.exists():
        return
    try:
        dados = json.loads(arquivo.read_text(encoding="utf-8"))
    except Exception:
        print(f"Aviso: não consegui ler {arquivo}; numerando pelos links.", file=sys.stderr)
        return
    for temp in dados.get("temporadas", []):
        for ep in temp.get("episodios", []):
            if ep.get("url") and ep.get("temporada") is not None and ep.get("episodio") is not None:
                _NUMEROS[ep["url"]] = (ep["temporada"], ep["episodio"])


def _temp_ep(url: str) -> tuple[int | None, int | None]:
    if url in _NUMEROS:
        return _NUMEROS[url]
    rotulo = _rotulo(url) + "/"
    m = re.search(r"-(\d+)x(\d+)(?:-|/|$)", rotulo)
    if m:
        return int(m.group(1)), int(m.group(2))
    m = re.search(r"-episodio-(\d+)(?:-|/|$)", rotulo)  # séries sem temporada: ...-episodio-01-dublado-online
    return (1, int(m.group(1))) if m else (None, None)


def _parse_numeros(texto: str) -> set[int]:
    """'1,3,5-7' -> {1, 3, 5, 6, 7}"""
    nums: set[int] = set()
    for parte in texto.replace(" ", "").split(","):
        if not parte:
            continue
        m = re.fullmatch(r"(\d+)(?:-(\d+))?", parte)
        if not m:
            raise argparse.ArgumentTypeError(f"intervalo inválido: {parte!r} (use ex.: 1,3,5-7)")
        a, b = int(m.group(1)), int(m.group(2) or m.group(1))
        nums.update(range(min(a, b), max(a, b) + 1))
    return nums


def _parse_eps(texto: str) -> set[tuple[int, int]]:
    """'2x05,3x01-3x04' (ou 3x01-04) -> {(2,5), (3,1), (3,2), (3,3), (3,4)}"""
    eps: set[tuple[int, int]] = set()
    for parte in texto.replace(" ", "").lower().split(","):
        if not parte:
            continue
        m = re.fullmatch(r"(\d+)x(\d+)(?:-(?:(\d+)x)?(\d+))?", parte)
        if not m or (m.group(3) and int(m.group(3)) != int(m.group(1))):
            raise argparse.ArgumentTypeError(f"episódio inválido: {parte!r} (use ex.: 2x05 ou 3x01-3x04)")
        t, a = int(m.group(1)), int(m.group(2))
        b = int(m.group(4) or a)
        eps.update((t, e) for e in range(min(a, b), max(a, b) + 1))
    return eps


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("links", help="arquivo com URLs de episódios, uma por linha (o <slug>-links.txt do passo 1)")
    ap.add_argument("-o", "--saida", help="JSON de saída/cache (padrão: scripts/aniture/output/<nome>-videos.json)")
    ap.add_argument("--txt", help="arquivo só com as URLs dos vídeos (padrão: scripts/aniture/output/<nome>-videos.txt)")
    ap.add_argument("--user-agent", default=USER_AGENT_PADRAO,
                    help="User-Agent usado para resolver; o player precisa usar o MESMO")
    ap.add_argument("--workers", type=int, default=8, help="requisições simultâneas ao Blogger. Padrão: 8")
    ap.add_argument("-t", "--temporadas", type=_parse_numeros, help="temporadas, ex.: 1 | 1,3 | 5-7")
    ap.add_argument("-e", "--episodios", type=_parse_numeros, help="episódios dentro das temporadas, ex.: 1-5,10")
    ap.add_argument("--ep", type=_parse_eps, help="episódios específicos, ex.: 2x05,3x01-3x04")
    ap.add_argument("--pausa", type=float, default=3,
                    help="segundos de espera entre uma página de episódio e a próxima. Padrão: 3 (0 desliga)")
    ap.add_argument("--so-embeds", action="store_true", help="só coleta as URLs do player (passo 1)")
    ap.add_argument("--refazer-embeds", action="store_true", help="ignora o cache e reabre as páginas selecionadas")
    args = ap.parse_args()

    links = Path(args.links)
    if not links.exists() and links.parent == Path(".") and (PASTA_OUTPUT / links.name).exists():
        links = PASTA_OUTPUT / links.name
    nome = re.sub(r"-links$", "", links.stem)
    _carregar_numeros(links.with_name(f"{nome}-episodios.json"))
    PASTA_OUTPUT.mkdir(parents=True, exist_ok=True)
    saida = Path(args.saida) if args.saida else PASTA_OUTPUT / f"{nome}-videos.json"
    saida_txt = Path(args.txt) if args.txt else PASTA_OUTPUT / f"{nome}-videos.txt"

    urls = []
    for linha in links.read_text(encoding="utf-8").splitlines():
        linha = linha.strip()
        if linha and not linha.startswith("#") and linha not in urls:
            urls.append(linha)
    if not urls:
        print("Nenhuma URL no arquivo.", file=sys.stderr)
        return 1

    if args.temporadas or args.episodios or args.ep:
        def escolhido(u: str) -> bool:
            t, e = _temp_ep(u)
            if args.ep and (t, e) in args.ep:
                return True
            if not (args.temporadas or args.episodios):
                return False
            return (not args.temporadas or t in args.temporadas) and (not args.episodios or e in args.episodios)

        total = len(urls)
        urls = [u for u in urls if escolhido(u)]
        if not urls:
            print("Nenhum episódio do arquivo bate com a seleção.", file=sys.stderr)
            return 1
        print(f"Selecionados {len(urls)} de {total} episódios.", file=sys.stderr)

    cache: dict[str, dict] = {}
    if saida.exists():
        try:
            for it in json.loads(saida.read_text(encoding="utf-8")).get("episodios", []):
                cache[it["url"]] = it
        except Exception:
            print(f"Aviso: não consegui ler {saida} como cache, começando do zero.", file=sys.stderr)
    if args.refazer_embeds:
        for u in urls:
            cache.pop(u, None)

    def salvar():
        itens = []
        for u in urls:
            it = cache.setdefault(u, {"url": u})
            it["temporada"], it["episodio"] = _temp_ep(u)
            itens.append(it)
        # o JSON guarda TODOS os episódios já processados (também de execuções anteriores)
        todos = sorted(cache.values(), key=lambda i: (i.get("temporada") or 0, i.get("episodio") or 0, i["url"]))
        saida.write_text(json.dumps({
            "gerado_em": datetime.now().astimezone().isoformat(timespec="seconds"),
            "user_agent": args.user_agent,
            "aviso": "Links do googlevideo expiram (expira_em) e só funcionam no mesmo IP e com o mesmo User-Agent.",
            "episodios": [{"url": i["url"], "temporada": i["temporada"], "episodio": i["episodio"],
                           **{k: v for k, v in i.items() if k not in ("url", "temporada", "episodio")}}
                          for i in todos],
        }, ensure_ascii=False, indent=2), encoding="utf-8")
        return itens

    try:
        coletar_embeds(urls, cache, pausa_s=args.pausa)
    finally:
        salvar()  # não perde o progresso se der Ctrl+C no meio

    if args.so_embeds:
        print(f"\nURLs dos players salvas em {saida}", file=sys.stderr)
        return 0

    itens = salvar()
    resolver_videos(itens, args.user_agent, args.workers)
    itens = salvar()

    # o txt traz só os episódios selecionados nesta execução (links frescos)
    saida_txt.write_text("\n".join(i["video_url"] for i in itens if i.get("video_url")) + "\n", encoding="utf-8")

    ok = sum(1 for i in itens if i.get("video_url"))
    falhas = [i for i in itens if not i.get("video_url")]
    print(f"\n{ok}/{len(itens)} vídeos resolvidos -> {saida}", file=sys.stderr)
    print(f"URLs dos vídeos: {saida_txt}", file=sys.stderr)
    qs: dict[str, int] = {}
    for i in itens:
        if i.get("qualidade"):
            qs[i["qualidade"]] = qs.get(i["qualidade"], 0) + 1
    if qs:
        print("Qualidades: " + ", ".join(f"{q}: {n}" for q, n in sorted(qs.items(), key=lambda kv: -_altura(kv[0]))), file=sys.stderr)
    if falhas:
        print(f"{len(falhas)} com erro:", file=sys.stderr)
        for i in falhas[:20]:
            print(f"  {_rotulo(i['url'])}: {i.get('erro')}", file=sys.stderr)
    exp = min((i["expira_em"] for i in itens if i.get("expira_em")), default=None)
    if exp:
        print(f"Os links expiram por volta de {exp}. Rode de novo para renovar (sem navegador).", file=sys.stderr)
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())

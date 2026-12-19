"""
Baixa séries e filmes do redecanais.

Entrada: links do site (na linha de comando) e/ou arquivos .txt com um link por
linha (linhas vazias e começadas por # são ignoradas). Cada link pode ser:
  - a lista de episódios de uma série  (...-lista-de-episodios_XXXX.html)
  - um episódio                         (...-1a-temporada-episodio-01_XXXX.html)
  - um filme                            (...-dublado_XXXX.html)

Saída, já no padrão do Drive (scripts/redecanais/output/para-o-drive/):
    Série (Ano)/Season 01/Série - S01E01.mp4
    Filmes/Título (Ano).mp4
No fim gera um relatório (output/relatorio-AAAAMMDD-HHMMSS.txt) com tudo o que
foi baixado, o que já existia e o que deu erro.

Como funciona: a página do episódio/filme tem um player (/player3/server.php)
que devolve o link assinado do MP4. O link expira em ~1 hora, por isso é pedido
na hora de baixar e renovado sozinho se expirar no meio. Downloads interrompidos
continuam de onde pararam (arquivo .part); vídeos já baixados são pulados.

Dependências:
    python -m pip install requests beautifulsoup4
    (ffmpeg só é usado se algum vídeo vier em HLS/m3u8)

Uso:
    python scripts/redecanais/main.py links.txt
    python scripts/redecanais/main.py https://www.redecanais.ng/ei-arnold-lista-de-episodios_467455e22.html
    python scripts/redecanais/main.py links.txt -t 1-2          # só as temporadas 1 e 2 das séries
    python scripts/redecanais/main.py links.txt --listar        # só mostra o que seria baixado
"""

from __future__ import annotations

import argparse
import html as htmlmod
import re
import shutil
import subprocess
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from urllib.parse import urljoin, urlparse, parse_qs

import requests
from bs4 import BeautifulSoup, NavigableString, Tag

PASTA = Path(__file__).resolve().parent
PASTA_OUTPUT = PASTA / "output"
USER_AGENT = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
              "(KHTML, like Gecko) Chrome/140.0 Safari/537.36")
TAMANHO_PEDACO = 16 * 1024 * 1024

_lock = threading.Lock()


def log(msg: str, fim: str = "\n") -> None:
    with _lock:
        print(msg, end=fim, file=sys.stderr, flush=True)


def _mb(n: float) -> str:
    return f"{n / 1024 / 1024:.0f} MB"


def _seguro(nome: str) -> str:
    """Nome válido como arquivo/pasta no Windows."""
    nome = re.sub(r'[<>:"/\\|?*]', "", nome).strip().rstrip(".")
    return re.sub(r"\s+", " ", nome)


def _parse_numeros(texto: str) -> set[int]:
    nums: set[int] = set()
    for parte in texto.replace(" ", "").split(","):
        m = re.fullmatch(r"(\d+)(?:-(\d+))?", parte)
        if not m:
            raise argparse.ArgumentTypeError(f"intervalo inválido: {parte!r} (use ex.: 1,3,5-7)")
        a, b = int(m.group(1)), int(m.group(2) or m.group(1))
        nums.update(range(min(a, b), max(a, b) + 1))
    return nums


# --------------------------------------------------------------------------
# Itens a baixar
# --------------------------------------------------------------------------

@dataclass
class Item:
    origem: str            # link que veio da entrada
    pagina: str            # página do episódio/filme (tem o player)
    destino: Path
    rotulo: str            # ex.: "Ei Arnold! S01E01" ou "O Espanta Tubarões (2004)"
    status: str = "pendente"
    detalhe: str = ""
    tamanho: int = 0


@dataclass
class Entrada:
    link: str
    tipo: str = "?"        # série, episódio, filme
    titulo: str = ""
    itens: list[Item] = field(default_factory=list)
    erro: str = ""


class Site:
    def __init__(self) -> None:
        self.s = requests.Session()
        self.s.headers["User-Agent"] = USER_AGENT

    def get(self, url: str, referer: str | None = None, tentativas: int = 4) -> requests.Response:
        for i in range(1, tentativas + 1):
            try:
                r = self.s.get(url, timeout=30, headers={"Referer": referer} if referer else None)
                if r.status_code < 500 and r.status_code != 429:
                    return r
            except requests.RequestException:
                if i == tentativas:
                    raise
            time.sleep(3 * i)
        return r

    def pagina(self, url: str) -> BeautifulSoup:
        r = self.get(url)
        r.raise_for_status()
        return BeautifulSoup(r.text, "html.parser")


def _titulo_e_ano(soup: BeautifulSoup) -> tuple[str, int | None]:
    """'Ei Arnold! (Dublado) - 1996 - 1080p - RedeCanais' -> ('Ei Arnold!', 1996)"""
    meta = soup.find("meta", attrs={"name": "title"})
    texto = meta["content"] if meta and meta.get("content") else (soup.title.get_text() if soup.title else "")
    partes = [p.strip() for p in texto.split(" - ")]
    nome = re.sub(r"\s*\((Dublado|Legendado|Nacional|Dual Áudio|Dual Audio)\)\s*", " ", partes[0], flags=re.I).strip()
    ano = next((int(p) for p in partes[1:] if re.fullmatch(r"(19|20)\d\d", p)), None)
    return nome, ano


def _nome_pasta(nome: str, ano: int | None) -> str:
    return _seguro(f"{nome} ({ano})" if ano else nome)


def episodios_da_lista(soup: BeautifulSoup, base: str) -> list[tuple[int, int, str, str]]:
    """Lê a lista de episódios: (temporada, episódio, título, url) na ordem da página."""
    eps: list[tuple[int, int, str, str]] = []
    temporada, ultimo_ep, ultimo_titulo = 1, None, ""
    corpo = soup.select_one("article, .entry-content, .post, main") or soup.body or soup
    for no in corpo.descendants:
        if isinstance(no, NavigableString):
            texto = " ".join(str(no).split())
            m = re.search(r"(\d+)\s*[ªº°a]?\s*Temporada", texto, re.I)
            if m and len(texto) < 40:
                temporada = int(m.group(1))
                continue
            m = re.match(r"Epis[óo]dio\s*(\d+)\s*[-–:]?\s*(.*?)\s*[-–]?\s*$", texto, re.I)
            if m:
                ultimo_ep, ultimo_titulo = int(m.group(1)), m.group(2).strip(" -–")
        elif isinstance(no, Tag) and no.name == "a" and no.get("href", "").endswith(".html"):
            if "assistir" not in no.get_text(strip=True).lower():
                continue
            url = urljoin(base, no["href"])
            mu = re.search(r"-(\d+)a-temporada-episodio-(\d+)", url)
            if mu:  # o link é a fonte mais confiável do número
                t, e = int(mu.group(1)), int(mu.group(2))
            elif ultimo_ep is not None:
                t, e = temporada, ultimo_ep
            else:
                continue
            eps.append((t, e, ultimo_titulo, url))
            ultimo_ep, ultimo_titulo = None, ""
    vistos, unicos = set(), []
    for ep in eps:
        if ep[3] not in vistos:
            vistos.add(ep[3])
            unicos.append(ep)
    return unicos


def expandir(site: Site, link: str, saida: Path, temporadas: set[int] | None) -> Entrada:
    ent = Entrada(link)
    try:
        soup = site.pagina(link)
    except Exception as e:
        ent.erro = f"não consegui abrir a página: {e}"
        return ent
    nome, ano = _titulo_e_ano(soup)
    ent.titulo = f"{nome} ({ano})" if ano else nome
    tem_player = bool(soup.select_one("iframe#rcPlayer, iframe[data-antigo]"))
    eps = episodios_da_lista(soup, link)

    if eps and not tem_player:
        ent.tipo = "série"
        if temporadas:
            eps = [e for e in eps if e[0] in temporadas]
        larg = {t: (3 if max(e for tt, e, _, _ in eps if tt == t) > 99 else 2) for t, *_ in eps}
        pasta = saida / _nome_pasta(nome, ano)
        for t, e, titulo, url in eps:
            arq = f"{_seguro(nome)} - S{t:02d}E{e:0{larg[t]}d}.mp4"
            ent.itens.append(Item(link, url, pasta / f"Season {t:02d}" / arq, f"{nome} S{t:02d}E{e:0{larg[t]}d}"))
        if not ent.itens:
            ent.erro = "nenhum episódio na seleção"
        return ent

    if not tem_player:
        ent.erro = "a página não tem player nem lista de episódios"
        return ent

    m = re.search(r"-(\d+)a-temporada-episodio-(\d+)", link)
    serie_url = re.search(r'"partOfSeries"\s*:\s*\{[^}]*"url"\s*:\s*"([^"]+)"', str(soup))
    if m and serie_url:
        # episódio avulso: lê a lista da série para o nome/pasta ficarem iguais aos da série inteira
        t, e = int(m.group(1)), int(m.group(2))
        da_serie = expandir(site, serie_url.group(1).replace("\\/", "/"), saida, None)
        escolhido = [i for i in da_serie.itens if i.pagina == link or i.rotulo.endswith(f"S{t:02d}E{e:02d}")
                     or i.rotulo.endswith(f"S{t:02d}E{e:03d}")]
        if escolhido:
            ent.tipo, ent.titulo = "episódio", da_serie.titulo
            for i in escolhido[:1]:
                i.origem, i.pagina = link, link
                ent.itens.append(i)
            return ent
    if m:  # sem link da série: usa o título da página do episódio
        ent.tipo = "episódio"
        t, e = int(m.group(1)), int(m.group(2))
        serie = re.sub(r"\s*-?\s*\d+ª Temporada.*$", "", nome).strip() or nome
        arq = f"{_seguro(serie)} - S{t:02d}E{e:02d}.mp4"
        ent.itens.append(Item(link, link, saida / _nome_pasta(serie, ano) / f"Season {t:02d}" / arq,
                              f"{serie} S{t:02d}E{e:02d}"))
    else:
        ent.tipo = "filme"
        ent.itens.append(Item(link, link, saida / "Filmes" / f"{_nome_pasta(nome, ano)}.mp4", ent.titulo))
    return ent


# --------------------------------------------------------------------------
# Página do episódio/filme -> link do MP4
# --------------------------------------------------------------------------

def resolver_video(site: Site, pagina: str) -> tuple[str, str]:
    """Devolve (url do vídeo, formato 'file' ou 'hls')."""
    soup = site.pagina(pagina)
    iframe = soup.select_one("iframe[data-antigo]")
    if not iframe:
        raise RuntimeError("sem player na página")
    player = urljoin(pagina, htmlmod.unescape(iframe["data-antigo"]))
    r = site.get(player, referer=pagina)
    r.raise_for_status()
    m = re.search(r'var\s+SRC\s*=\s*"([^"]+)"', r.text)
    if not m or not m.group(1).strip():
        raise RuntimeError("o player não devolveu link de vídeo (vídeo removido?)")
    fmt = re.search(r'var\s+SOURCE_FORMAT\s*=\s*"([^"]*)"', r.text)
    url = urljoin(player, m.group(1).replace("\\/", "/"))
    return url, (fmt.group(1) if fmt else "file")


def _expira(url: str) -> float | None:
    exp = parse_qs(urlparse(url).query).get("exp")
    return float(exp[0]) if exp and exp[0].isdigit() else None


def baixar(site: Site, item: Item, progresso: bool) -> None:
    if item.destino.exists() and item.destino.stat().st_size > 0:
        item.status, item.tamanho = "já existia", item.destino.stat().st_size
        return
    item.destino.parent.mkdir(parents=True, exist_ok=True)
    url, fmt = resolver_video(site, item.pagina)

    if fmt == "hls":
        ff = shutil.which("ffmpeg")
        if not ff:
            raise RuntimeError("vídeo em HLS e o ffmpeg não está instalado")
        tmp = item.destino.with_suffix(".part.mp4")
        cmd = [ff, "-y", "-loglevel", "error", "-user_agent", USER_AGENT, "-i", url, "-c", "copy", str(tmp)]
        if subprocess.call(cmd) != 0:
            raise RuntimeError("ffmpeg falhou ao baixar o HLS")
        tmp.replace(item.destino)
    else:
        parcial = item.destino.with_suffix(".mp4.part")
        pos = parcial.stat().st_size if parcial.exists() else 0
        total: int | None = None
        renovacoes, t0, pos0, ultimo = 0, time.time(), pos, 0.0
        with open(parcial, "ab") as f:
            while total is None or pos < total:
                exp = _expira(url)
                if exp and exp - time.time() < 60:
                    url, _ = resolver_video(site, item.pagina)
                fim = pos + TAMANHO_PEDACO - 1 if total is None else min(pos + TAMANHO_PEDACO, total) - 1
                try:
                    r = site.s.get(url, headers={"Range": f"bytes={pos}-{fim}"}, timeout=(15, 90))
                except requests.RequestException as e:
                    renovacoes += 1
                    if renovacoes > 8:
                        raise RuntimeError(f"falhas de rede seguidas ({e.__class__.__name__})")
                    time.sleep(3 * renovacoes)
                    continue
                if r.status_code in (401, 403, 404, 410) and renovacoes < 4:
                    renovacoes += 1
                    url, _ = resolver_video(site, item.pagina)
                    continue
                if r.status_code == 416 and pos > 0:
                    break
                if r.status_code >= 500 and renovacoes < 8:
                    renovacoes += 1
                    time.sleep(3 * renovacoes)
                    continue
                r.raise_for_status()
                if r.status_code == 200:  # servidor ignorou o Range
                    f.seek(0)
                    f.truncate()
                    f.write(r.content)
                    pos = total = f.tell()
                    break
                if total is None:
                    cr = r.headers.get("Content-Range", "")
                    total = int(cr.rsplit("/", 1)[-1]) if "/" in cr and not cr.endswith("*") else None
                if not r.content:
                    break
                f.write(r.content)
                pos += len(r.content)
                if total is None and len(r.content) < TAMANHO_PEDACO:
                    total = pos
                if progresso and total and time.time() - ultimo > 0.5:
                    ultimo = time.time()
                    vel = (pos - pos0) / max(ultimo - t0, 0.001)
                    log(f"\r  {item.rotulo}: {pos * 100 / total:5.1f}%  {_mb(pos)}/{_mb(total)}  "
                        f"{vel / 1024 / 1024:.1f} MB/s   ", fim="")
        if progresso and total:
            log("")
        if total and pos < total:
            raise RuntimeError(f"download incompleto ({_mb(pos)} de {_mb(total)}); rode de novo para continuar")
        parcial.replace(item.destino)
    item.status, item.tamanho = "baixado", item.destino.stat().st_size


# --------------------------------------------------------------------------
# Relatório
# --------------------------------------------------------------------------

def relatorio(entradas: list[Entrada], saida: Path, inicio: datetime) -> Path:
    itens = [i for e in entradas for i in e.itens]
    cont = {s: sum(1 for i in itens if i.status == s) for s in ("baixado", "já existia", "erro", "pendente", "repetido")}
    total_bytes = sum(i.tamanho for i in itens if i.status == "baixado")
    dur = datetime.now() - inicio
    linhas = [
        "RELATÓRIO DE DOWNLOAD - redecanais",
        f"Início: {inicio:%d/%m/%Y %H:%M:%S}   Duração: {str(dur).split('.')[0]}",
        f"Pasta: {saida}",
        "",
        f"Links de entrada: {len(entradas)}  ({sum(1 for e in entradas if e.erro)} com erro ao abrir)",
        f"Vídeos: {len(itens)}  |  baixados: {cont['baixado']} ({_mb(total_bytes)})  |  já existiam: "
        f"{cont['já existia']}  |  erro: {cont['erro']}  |  não processados: {cont['pendente']}"
        + (f"  |  repetidos na entrada: {cont['repetido']}" if cont["repetido"] else ""),
        "",
    ]
    for e in entradas:
        linhas.append("=" * 78)
        linhas.append(f"[{e.tipo}] {e.titulo or '(sem título)'}")
        linhas.append(f"  {e.link}")
        if e.erro:
            linhas.append(f"  ERRO: {e.erro}")
        if e.itens:
            c = {s: sum(1 for i in e.itens if i.status == s) for s in cont}
            linhas.append(f"  {len(e.itens)} vídeo(s): {c['baixado']} baixado(s), {c['já existia']} já existia(m), "
                          f"{c['erro']} com erro" + (f", {c['pendente']} não processado(s)" if c["pendente"] else ""))
            for i in e.itens:
                if i.status in ("erro", "pendente", "repetido"):
                    linhas.append(f"    {i.status.upper()}: {i.rotulo}  {i.detalhe}  ({i.pagina})")
            if e.tipo != "série" or len(e.itens) <= 3:
                for i in e.itens:
                    if i.status in ("baixado", "já existia"):
                        linhas.append(f"    {i.status}: {i.destino.relative_to(saida)}  ({_mb(i.tamanho)})")
    com_erro = [e.link for e in entradas if e.erro] + sorted({i.pagina for i in itens if i.status == "erro"})
    if com_erro:
        linhas += ["", "=" * 78, "LINKS COM ERRO (copie para um .txt para tentar de novo):"]
        linhas += list(dict.fromkeys(com_erro))
    PASTA_OUTPUT.mkdir(parents=True, exist_ok=True)
    arq = PASTA_OUTPUT / f"relatorio-{inicio:%Y%m%d-%H%M%S}.txt"
    arq.write_text("\n".join(linhas) + "\n", encoding="utf-8")
    return arq


# --------------------------------------------------------------------------

def ler_entrada(args: list[str]) -> list[str]:
    links: list[str] = []
    for a in args:
        if re.match(r"https?://", a):
            links.append(a.strip())
            continue
        p = Path(a)
        if not p.exists():
            raise SystemExit(f"Arquivo não encontrado: {a}")
        for linha in p.read_text(encoding="utf-8-sig").splitlines():
            linha = linha.strip()
            if linha and not linha.startswith("#"):
                links.append(linha)
    return list(dict.fromkeys(links))


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("entrada", nargs="+", help="links do site e/ou arquivos .txt com um link por linha")
    ap.add_argument("-d", "--destino", help="pasta de saída. Padrão: scripts/redecanais/output/para-o-drive/")
    ap.add_argument("-t", "--temporadas", type=_parse_numeros, help="só estas temporadas das séries, ex.: 1,3-4")
    ap.add_argument("--workers", type=int, default=3, help="downloads simultâneos. Padrão: 3")
    ap.add_argument("--listar", action="store_true", help="só lista o que seria baixado, sem baixar")
    args = ap.parse_args()

    inicio = datetime.now()
    saida = Path(args.destino) if args.destino else PASTA_OUTPUT / "para-o-drive"
    links = ler_entrada(args.entrada)
    if not links:
        log("Nenhum link na entrada.")
        return 1
    site = Site()

    log(f"{len(links)} link(s) na entrada. Lendo as páginas...")
    entradas: list[Entrada] = []
    for n, link in enumerate(links, 1):
        ent = expandir(site, link, saida, args.temporadas)
        entradas.append(ent)
        if ent.erro:
            log(f"  [{n}/{len(links)}] ERRO: {ent.erro}  ({link})")
        else:
            temps = sorted({i.destino.parent.name for i in ent.itens}) if ent.tipo == "série" else []
            log(f"  [{n}/{len(links)}] {ent.tipo}: {ent.titulo} - {len(ent.itens)} vídeo(s)"
                + (f" em {len(temps)} temporada(s)" if temps else ""))

    # o mesmo vídeo pode vir de duas entradas (ex.: a série e um episódio dela): baixa uma vez só
    itens, destinos = [], set()
    for i in (i for e in entradas for i in e.itens):
        if i.destino in destinos:
            i.status, i.detalhe = "repetido", "já vem de outro link da entrada"
        else:
            destinos.add(i.destino)
            itens.append(i)
    if args.listar:
        for i in itens:
            log(f"  {i.destino.relative_to(saida)}  <-  {i.pagina}")
        return 0

    log(f"\nBaixando {len(itens)} vídeo(s) para {saida}")
    progresso = args.workers == 1

    def tarefa(item: Item) -> Item:
        try:
            baixar(site, item, progresso)
        except Exception as e:
            item.status, item.detalhe = "erro", str(e) or e.__class__.__name__
        return item

    try:
        with ThreadPoolExecutor(max_workers=max(1, args.workers)) as ex:
            futs = [ex.submit(tarefa, i) for i in itens]
            for n, fut in enumerate(as_completed(futs), 1):
                i = fut.result()
                extra = f" ({_mb(i.tamanho)})" if i.status == "baixado" else (f": {i.detalhe}" if i.detalhe else "")
                log(f"[{n}/{len(itens)}] {i.rotulo}: {i.status}{extra}")
    except KeyboardInterrupt:
        log("\nInterrompido. Rode de novo com a mesma entrada para continuar de onde parou.")
    finally:
        arq = relatorio(entradas, saida, inicio)

    erros = sum(1 for i in itens if i.status == "erro") + sum(1 for e in entradas if e.erro)
    log("\n" + arq.read_text(encoding="utf-8").split("\n\n", 2)[1])
    log(f"\nRelatório completo: {arq}")
    return 0 if not erros else 1


if __name__ == "__main__":
    sys.exit(main())

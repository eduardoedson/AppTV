"""
Baixa episódios do YouTube (canal, playlist ou vídeo solto) no padrão do Drive.

Entrada: links na linha de comando e/ou arquivos .txt com um link por linha
(linhas vazias e começadas por # são ignoradas). Cada link pode ser:
  - um canal          (https://www.youtube.com/@canal/videos)
  - uma playlist      (https://www.youtube.com/playlist?list=...)
  - um vídeo          (https://www.youtube.com/watch?v=...)

A temporada e o episódio saem do título do vídeo, por exemplo:
  "Floribella Segunda Temporada - Capítulo 12 (Completo)"  -> S02E12
  "Floribella Season 2 - Chapter 140 (Complete)"           -> S02E140
Vídeos curtos (resumos, comerciais, shorts) e vídeos sem número de episódio são
ignorados. Se houver dois vídeos para o mesmo episódio, fica o mais longo.

Saída, já no padrão do Drive (scripts/youtube/output/para-o-drive/):
    Série (Ano)/Season 02/Série - S02E12.mp4
No fim gera um relatório (output/relatorio-AAAAMMDD-HHMMSS.txt) com o que foi
baixado, o que já existia, o que foi ignorado e o que deu erro.

Dependências:
    python -m pip install -U yt-dlp
    ffmpeg no PATH (junta o vídeo e o áudio em .mp4)

Uso:
    python scripts/youtube/main.py https://www.youtube.com/@novelafloribellabrasil1397/videos --ano 2006
    python scripts/youtube/main.py links.txt --serie "Floribella" --ano 2006
    python scripts/youtube/main.py <link> --listar            # só mostra o que seria baixado
    python scripts/youtube/main.py <link> -t 2 -e 1-50        # só a temporada 2, episódios 1 a 50
    python scripts/youtube/main.py <link> --temporada 2       # força a temporada (títulos sem temporada)
"""

from __future__ import annotations

import argparse
import random
import re
import sys
import time
from collections import Counter
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

try:
    import yt_dlp
except ImportError:
    raise SystemExit("Falta o yt-dlp: python -m pip install -U yt-dlp")

PASTA = Path(__file__).resolve().parent
PASTA_OUTPUT = PASTA / "output"

PALAVRAS_TEMPORADA = {
    "primeira": 1, "first": 1, "one": 1,
    "segunda": 2, "second": 2, "two": 2,
    "terceira": 3, "third": 3, "three": 3,
    "quarta": 4, "fourth": 4, "four": 4,
    "quinta": 5, "fifth": 5, "five": 5,
}
RE_TEMPORADA = re.compile(r"\b(?:temporada|season|t)\s*(\d+)\b|(\d+)\s*[ªº°]?\s*temporada", re.I)
RE_TEMPORADA_PALAVRA = re.compile(
    r"\b(" + "|".join(PALAVRAS_TEMPORADA) + r")\s+(?:temporada|season)\b|\b(?:temporada|season)\s+("
    + "|".join(PALAVRAS_TEMPORADA) + r")\b", re.I)
RE_EPISODIO = re.compile(
    r"\b(?:cap[ií]tulos?|chapters?|epis[oó]dios?|episodes?|ep\.?)\s*(\d+)(?:\s*(?:e|and|&|-)\s*(\d+))?", re.I)
RE_SXXEYY = re.compile(r"\bS(\d+)\s*E(\d+)\b", re.I)


def log(msg: str) -> None:
    print(msg, flush=True)


class BloqueioYouTube(RuntimeError):
    """O YouTube pediu para confirmar que não é um robô: continuar só piora o bloqueio."""


RE_BLOQUEIO = re.compile(r"confirm you.?re not a bot|sign in to confirm|HTTP Error 429|too many requests", re.I)


class _Silencio:
    """Logger do yt-dlp: os erros já são tratados (e repetidos) pelo script."""
    def debug(self, msg): pass
    def info(self, msg): pass
    def warning(self, msg): pass
    def error(self, msg): pass


def _mb(n: float) -> str:
    return f"{n / 1024 / 1024:.0f} MB" if n < 1024 ** 3 else f"{n / 1024 ** 3:.2f} GB"


def _seguro(nome: str) -> str:
    nome = re.sub(r'[<>:"/\\|?*]', "", nome)
    return re.sub(r"\s+", " ", nome).strip(" .")


def _parse_numeros(texto: str) -> set[int]:
    nums: set[int] = set()
    for parte in texto.split(","):
        parte = parte.strip()
        if "-" in parte:
            a, b = parte.split("-", 1)
            nums.update(range(int(a), int(b) + 1))
        elif parte:
            nums.add(int(parte))
    return nums


def _duracao(seg: float | None) -> str:
    if not seg:
        return "?"
    seg = int(seg)
    return f"{seg // 3600}:{seg % 3600 // 60:02d}:{seg % 60:02d}" if seg >= 3600 else f"{seg // 60}:{seg % 60:02d}"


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


# --------------------------------------------------------------------------

@dataclass
class Item:
    video_id: str
    titulo: str
    url: str
    duracao: float | None
    temporada: int | None = None
    episodio: int | None = None
    episodio_fim: int | None = None
    destino: Path | None = None
    status: str = "pendente"   # pendente, baixado, já existia, erro, ignorado, repetido, filtrado
    detalhe: str = ""
    tamanho: int = 0

    @property
    def rotulo(self) -> str:
        if self.temporada is None or self.episodio is None:
            return self.titulo
        fim = f"-E{self.episodio_fim:02d}" if self.episodio_fim else ""
        return f"S{self.temporada:02d}E{self.episodio:02d}{fim}"


@dataclass
class Entrada:
    link: str
    titulo: str = ""
    itens: list[Item] = field(default_factory=list)
    erro: str = ""


def temporada_do_titulo(titulo: str) -> int | None:
    m = RE_SXXEYY.search(titulo)
    if m:
        return int(m.group(1))
    m = RE_TEMPORADA_PALAVRA.search(titulo)
    if m:
        return PALAVRAS_TEMPORADA[(m.group(1) or m.group(2)).lower()]
    m = RE_TEMPORADA.search(titulo)
    if m:
        return int(m.group(1) or m.group(2))
    return None


def episodio_do_titulo(titulo: str) -> tuple[int | None, int | None]:
    m = RE_SXXEYY.search(titulo)
    if m:
        return int(m.group(2)), None
    m = RE_EPISODIO.search(titulo)
    if not m:
        return None, None
    ini = int(m.group(1))
    fim = int(m.group(2)) if m.group(2) else None
    return ini, (fim if fim and fim > ini else None)


def serie_do_titulo(titulos: list[str]) -> str | None:
    """Nome da série = o começo mais comum dos títulos, antes de 'Temporada', 'Season', ' - ', etc."""
    corte = re.compile(r"\s*(?:\b(?:" + "|".join(PALAVRAS_TEMPORADA) + r")\s+(?:temporada|season)\b|\b(?:temporada|season)\b"
                       r"|\d+\s*[ªº°]?\s*temporada|\s-\s|\||\bcap[ií]tulo|\bchapter|\bepis[oó]dio|\bepisode|\bS\d+E\d+)", re.I)
    nomes = Counter()
    for t in titulos:
        m = corte.search(t)
        nome = (t[:m.start()] if m else "").strip(" -|:")
        if nome:
            nomes[nome] += 1
    return nomes.most_common(1)[0][0] if nomes else None


def listar(link: str, opts_base: dict) -> tuple[str, list[Item]]:
    opts = {**opts_base, "extract_flat": "in_playlist", "skip_download": True}
    with yt_dlp.YoutubeDL(opts) as ydl:
        info = ydl.extract_info(link, download=False)
    entradas = info.get("entries")
    if entradas is None:
        entradas = [info]
    itens: list[Item] = []
    for e in entradas:
        if not e:
            continue
        # canais com várias abas (Vídeos, Shorts...) vêm como playlists dentro da playlist
        if e.get("_type") == "playlist" or (e.get("entries") is not None):
            itens += listar(e.get("url") or e.get("webpage_url"), opts_base)[1]
            continue
        vid = e.get("id")
        url = e.get("url") or e.get("webpage_url") or f"https://www.youtube.com/watch?v={vid}"
        if not url.startswith("http"):
            url = f"https://www.youtube.com/watch?v={vid}"
        itens.append(Item(vid, e.get("title") or vid, url, e.get("duration")))
    return info.get("title") or link, itens


def preparar(entradas: list[Entrada], args) -> list[Item]:
    todos = [i for e in entradas for i in e.itens]
    serie = args.serie or serie_do_titulo([i.titulo for i in todos])
    if not serie:
        raise SystemExit("Não consegui descobrir o nome da série pelos títulos. Use --serie \"Nome\".")
    pasta_serie = args.destino / _seguro(f"{serie} ({args.ano})" if args.ano else serie)
    log(f"Série: {serie}" + (f" ({args.ano})" if args.ano else "") + f"  ->  {pasta_serie}")

    vistos: dict[str, Item] = {}
    for i in todos:
        if i.video_id in vistos:
            i.status, i.detalhe = "repetido", "o mesmo vídeo aparece em mais de um link"
            continue
        vistos[i.video_id] = i
        i.temporada = args.temporada or temporada_do_titulo(i.titulo) or 1
        i.episodio, i.episodio_fim = episodio_do_titulo(i.titulo)
        if i.duracao is not None and i.duracao < args.min_duracao:
            i.status, i.detalhe = "ignorado", f"curto demais ({_duracao(i.duracao)}), provavelmente resumo/comercial"
        elif i.episodio is None:
            i.status, i.detalhe = "ignorado", "sem número de episódio no título"
        elif args.temporadas and i.temporada not in args.temporadas:
            i.status, i.detalhe = "filtrado", "fora das temporadas pedidas"
        elif args.episodios and i.episodio not in args.episodios:
            i.status, i.detalhe = "filtrado", "fora dos episódios pedidos"

    # mesmo episódio em mais de um vídeo: fica o mais longo
    por_ep: dict[tuple[int, int], list[Item]] = {}
    for i in todos:
        if i.status == "pendente":
            por_ep.setdefault((i.temporada, i.episodio), []).append(i)
    for (_, _), grupo in por_ep.items():
        grupo.sort(key=lambda x: x.duracao or 0, reverse=True)
        for outro in grupo[1:]:
            outro.status = "repetido"
            outro.detalhe = f"mesmo episódio que \"{grupo[0].titulo}\" (fica o mais longo)"

    fila = [i for i in todos if i.status == "pendente"]
    for i in fila:
        nome = _seguro(f"{serie} - {i.rotulo}.mp4")
        i.destino = pasta_serie / f"Season {i.temporada:02d}" / nome
        if i.destino.exists() and i.destino.stat().st_size > 0:
            i.status, i.tamanho = "já existia", i.destino.stat().st_size
    fila.sort(key=lambda x: (x.temporada, x.episodio))
    return fila


def baixar(item: Item, opts_base: dict, progresso: bool) -> None:
    item.destino.parent.mkdir(parents=True, exist_ok=True)
    base = item.destino.with_suffix("")

    def gancho(d):
        if not progresso:
            return
        if d["status"] == "downloading":
            total = d.get("total_bytes") or d.get("total_bytes_estimate") or 0
            feito = d.get("downloaded_bytes") or 0
            pct = f"{feito * 100 / total:5.1f}%" if total else "  ?  "
            vel = d.get("speed") or 0
            print(f"\r    {pct}  {_mb(feito)}/{_mb(total)}  {vel / 1024 / 1024:.1f} MB/s   ", end="", flush=True)
        elif d["status"] == "finished":
            print("\r" + " " * 70 + "\r", end="", flush=True)

    opts = {
        **opts_base,
        "format": f"bv*[height<={opts_base['_altura']}][ext=mp4]+ba[ext=m4a]/b[height<={opts_base['_altura']}][ext=mp4]"
                  f"/bv*[height<={opts_base['_altura']}]+ba/b",
        "merge_output_format": "mp4",
        "outtmpl": str(base) + ".%(ext)s",
        "continuedl": True,
        "retries": 10,
        "fragment_retries": 10,
        "progress_hooks": [gancho],
        "noprogress": True,
    }
    opts.pop("_altura")
    ultimo_erro = ""
    for tentativa in range(1, 4):
        try:
            with yt_dlp.YoutubeDL(opts) as ydl:
                ydl.download([item.url])
            break
        except Exception as e:  # yt_dlp.utils.DownloadError e afins
            ultimo_erro = re.sub(r"\x1b\[[0-9;]*m", "", str(e)).replace("ERROR: ", "").strip()
            if RE_BLOQUEIO.search(ultimo_erro):
                raise BloqueioYouTube(ultimo_erro)
            if tentativa < 3 and not re.search(r"private|unavailable|removed|copyright|members", ultimo_erro, re.I):
                log(f"    tentativa {tentativa} falhou ({ultimo_erro[:120]}); tentando de novo...")
                time.sleep(5 * tentativa)
                continue
            raise RuntimeError(ultimo_erro)
    final = base.with_suffix(".mp4")
    if not final.exists():
        outros = [p for p in base.parent.glob(base.name + ".*") if p.suffix not in (".part", ".ytdl")]
        if not outros:
            raise RuntimeError("o download terminou mas o arquivo não apareceu")
        outros[0].rename(final)
    item.tamanho = final.stat().st_size


def relatorio(entradas: list[Entrada], saida: Path, inicio: datetime) -> Path:
    itens = [i for e in entradas for i in e.itens]
    estados = ("baixado", "já existia", "erro", "pendente", "ignorado", "repetido", "filtrado")
    cont = {s: sum(1 for i in itens if i.status == s) for s in estados}
    total_bytes = sum(i.tamanho for i in itens if i.status == "baixado")
    dur = datetime.now() - inicio
    linhas = [
        "RELATÓRIO DE DOWNLOAD - youtube",
        f"Início: {inicio:%d/%m/%Y %H:%M:%S}   Duração: {str(dur).split('.')[0]}",
        f"Pasta: {saida}",
        "",
        f"Links de entrada: {len(entradas)}  ({sum(1 for e in entradas if e.erro)} com erro ao abrir)",
        f"Vídeos: {len(itens)}  |  baixados: {cont['baixado']} ({_mb(total_bytes)})  |  já existiam: {cont['já existia']}"
        f"  |  erro: {cont['erro']}  |  não processados: {cont['pendente']}",
        f"Fora da fila: ignorados {cont['ignorado']}  |  repetidos {cont['repetido']}  |  filtrados {cont['filtrado']}",
        "",
    ]
    for e in entradas:
        linhas.append("=" * 78)
        linhas.append(f"{e.titulo or '(sem título)'}")
        linhas.append(f"  {e.link}")
        if e.erro:
            linhas.append(f"  ERRO: {e.erro}")
        for s in ("erro", "pendente", "ignorado", "repetido"):
            for i in e.itens:
                if i.status == s:
                    linhas.append(f"    {s.upper()}: {i.rotulo}  \"{i.titulo}\"  {i.detalhe}  ({i.url})")
        prontos = [i for i in e.itens if i.status in ("baixado", "já existia")]
        if prontos:
            linhas.append(f"    {len(prontos)} pronto(s):")
            for i in sorted(prontos, key=lambda x: (x.temporada, x.episodio)):
                linhas.append(f"      {i.status}: {i.destino.relative_to(saida)}  ({_mb(i.tamanho)})")
    # episódios que faltam na numeração (por temporada)
    faltas = []
    por_t: dict[int, set[int]] = {}
    for i in itens:
        if i.status in ("baixado", "já existia", "erro", "pendente") and i.episodio:
            por_t.setdefault(i.temporada, set()).update(range(i.episodio, (i.episodio_fim or i.episodio) + 1))
    for t, eps in sorted(por_t.items()):
        buracos = sorted(set(range(1, max(eps) + 1)) - eps)
        if buracos:
            faltas.append(f"  Temporada {t}: {', '.join(map(str, buracos))}")
    if faltas:
        linhas += ["", "=" * 78, "EPISÓDIOS QUE NÃO APARECEM EM NENHUM VÍDEO (ou só como resumo):"] + faltas
    com_erro = [e.link for e in entradas if e.erro] + [i.url for i in itens if i.status in ("erro", "pendente")]
    if com_erro:
        linhas += ["", "=" * 78, "LINKS COM ERRO (copie para um .txt para tentar de novo):"]
        linhas += list(dict.fromkeys(com_erro))
    PASTA_OUTPUT.mkdir(parents=True, exist_ok=True)
    arq = PASTA_OUTPUT / f"relatorio-{inicio:%Y%m%d-%H%M%S}.txt"
    arq.write_text("\n".join(linhas) + "\n", encoding="utf-8")
    return arq


def main() -> int:
    ap = argparse.ArgumentParser(description="Baixa episódios do YouTube no padrão do Drive.")
    ap.add_argument("entrada", nargs="+", help="links (canal, playlist, vídeo) e/ou arquivos .txt com um link por linha")
    ap.add_argument("-s", "--serie", help="nome da série. Padrão: descoberto pelos títulos dos vídeos")
    ap.add_argument("-a", "--ano", type=int, help="ano da série, para a pasta 'Série (Ano)'")
    ap.add_argument("--temporada", type=int, help="força esta temporada para todos os vídeos")
    ap.add_argument("-t", "--temporadas", type=_parse_numeros, help="só estas temporadas, ex.: 1,3-4")
    ap.add_argument("-e", "--episodios", type=_parse_numeros, help="só estes episódios, ex.: 1-20,25")
    ap.add_argument("--min-duracao", type=int, default=300,
                    help="ignora vídeos mais curtos que isto, em segundos (resumos, comerciais). Padrão: 300")
    ap.add_argument("--altura", type=int, default=1080, help="qualidade máxima (altura em pixels). Padrão: 1080")
    ap.add_argument("--cookies-do-navegador", metavar="NAVEGADOR",
                    help="usa os cookies do navegador (chrome, edge, firefox) para vídeos com restrição de idade")
    ap.add_argument("--cookies", type=Path, metavar="ARQUIVO",
                    help="arquivo cookies.txt (formato Netscape) de uma sessão do YouTube, para passar o bloqueio de robô")
    ap.add_argument("--pausa", type=float, default=15,
                    help="segundos de pausa entre episódios, para o YouTube não bloquear. Padrão: 15")
    ap.add_argument("-d", "--destino", type=Path, default=PASTA_OUTPUT / "para-o-drive",
                    help="pasta de saída. Padrão: scripts/youtube/output/para-o-drive/")
    ap.add_argument("--listar", action="store_true", help="só lista o que seria baixado, sem baixar")
    args = ap.parse_args()

    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    inicio = datetime.now()
    # o YouTube manda um desafio em JavaScript; sem um runtime para o resolver os links dão 403 a meio do download
    opts_base = {"quiet": True, "no_warnings": True, "logger": _Silencio(), "js_runtimes": {"node": {}}, "ignoreerrors": False, "_altura": args.altura}
    if args.cookies_do_navegador:
        opts_base["cookiesfrombrowser"] = (args.cookies_do_navegador,)
    if not args.cookies and not args.cookies_do_navegador:
        # um cookies.txt deixado na pasta do script é usado sozinho
        achados = sorted(PASTA.glob("*cookies*.txt"), key=lambda p: p.stat().st_mtime, reverse=True)
        if achados:
            args.cookies = achados[0]
            log(f"Usando os cookies de {args.cookies.name}")
    if args.cookies:
        if not args.cookies.exists():
            raise SystemExit(f"Arquivo de cookies não encontrado: {args.cookies}")
        opts_base["cookiefile"] = str(args.cookies)
    opts_lista = {k: v for k, v in opts_base.items() if k != "_altura"}

    entradas: list[Entrada] = []
    for link in ler_entrada(args.entrada):
        ent = Entrada(link)
        log(f"Listando {link} ...")
        try:
            ent.titulo, ent.itens = listar(link, opts_lista)
            log(f"  {ent.titulo}: {len(ent.itens)} vídeo(s)")
        except Exception as e:
            ent.erro = re.sub(r"\x1b\[[0-9;]*m", "", str(e)).replace("ERROR: ", "").strip()
            log(f"  ERRO: {ent.erro}")
        entradas.append(ent)

    fila = preparar(entradas, args)
    todos = [i for e in entradas for i in e.itens]
    for s in ("ignorado", "repetido", "filtrado"):
        n = sum(1 for i in todos if i.status == s)
        if n:
            log(f"  {n} {s}(s)" + (" (veja o relatório)" if s != "filtrado" and not args.listar else ""))
    falta = [i for i in fila if i.status == "pendente"]
    log(f"{len(fila)} episódio(s) na fila: {len(fila) - len(falta)} já existem, {len(falta)} para baixar.\n")

    if args.listar:
        for i in fila:
            log(f"  {i.rotulo:<14} {_duracao(i.duracao):>8}  {i.status:<10}  {i.titulo}")
        for i in todos:
            if i.status in ("ignorado", "repetido"):
                log(f"  {'-':<14} {_duracao(i.duracao):>8}  {i.status:<10}  {i.titulo}  ({i.detalhe})")
        return 0

    progresso = sys.stdout.isatty()
    try:
        for n, i in enumerate(falta, 1):
            if n > 1 and args.pausa > 0:
                time.sleep(args.pausa * random.uniform(0.7, 1.3))
            log(f"[{n}/{len(falta)}] {i.rotulo}  {i.titulo}")
            try:
                baixar(i, opts_base, progresso)
                i.status = "baixado"
                log(f"    ok  {_mb(i.tamanho)}  ->  {i.destino.relative_to(args.destino)}")
            except BloqueioYouTube as e:
                i.detalhe = "não baixado: o YouTube bloqueou (pede para confirmar que não é um robô)"
                log("\n    O YouTube bloqueou os downloads: está a pedir para confirmar que não é um robô.\n"
                    "    Parei aqui para não piorar o bloqueio. Opções:\n"
                    "      - esperar algumas horas e rodar de novo (continua de onde parou);\n"
                    "      - rodar com --cookies-do-navegador firefox (com a sessão do YouTube aberta no Firefox),\n"
                    "        ou com --cookies cookies.txt exportado do navegador.\n"
                    f"    Detalhe: {str(e)[:160]}")
                break
            except Exception as e:
                i.status, i.detalhe = "erro", str(e)[:300]
                log(f"    ERRO: {i.detalhe}")
    except KeyboardInterrupt:
        log("\nInterrompido. Rode de novo para continuar de onde parou.")
    finally:
        arq = relatorio(entradas, args.destino, inicio)
        erros = sum(1 for i in todos if i.status == "erro")
        log(f"\n{sum(1 for i in todos if i.status == 'baixado')} baixado(s), {erros} com erro. Relatório: {arq}")
    return 1 if erros else 0


if __name__ == "__main__":
    sys.exit(main())

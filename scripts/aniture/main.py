"""
Roda os 3 passos em sequência para uma série do aniture-pt.com.br:

  1. scrap_aniture.py            lista os episódios
  2. resolver_videos_aniture.py  resolve as URLs dos vídeos (só os selecionados)
  3. baixar_videos_aniture.py    baixa os MP4 (só os selecionados)

Uso:
    python scripts/aniture/main.py                                   # Os Simpsons, tudo
    python scripts/aniture/main.py <url-da-serie> -t 1
    python scripts/aniture/main.py <url-da-serie> -t 2 -e 1-5
    python scripts/aniture/main.py <url-da-serie> --ep 2x05,3x01-3x04
    python scripts/aniture/main.py <url-da-serie> -t 1 -d C:/Videos/Simpsons

Seleção (sem nenhuma = série inteira):
    -t 1,3,5-7           temporadas
    -e 1-5               episódios dentro das temporadas
    --ep 2x05,3x01-3x04  episódios específicos (soma com -t/-e)
"""

from __future__ import annotations

import argparse
import subprocess
import sys
import time
from pathlib import Path
from urllib.parse import urlparse

PASTA = Path(__file__).resolve().parent
PASTA_OUTPUT = PASTA / "output"
URL_PADRAO = "https://aniture-pt.com.br/animes-e-desenhos/os-simpsons/"

sys.path.insert(0, str(PASTA))
import resolver_videos_aniture as rv  # noqa: E402  (só para validar a seleção antes de começar)


def rodar(titulo: str, script: str, args: list[str]) -> None:
    print(f"\n{'=' * 70}\n{titulo}\n{'=' * 70}", file=sys.stderr, flush=True)
    r = subprocess.run([sys.executable, str(PASTA / script), *args])
    if r.returncode != 0:
        print(f"\n{script} terminou com erro (código {r.returncode}). Parando aqui.", file=sys.stderr)
        print("Rode o main de novo com os mesmos argumentos para continuar de onde parou.", file=sys.stderr)
        sys.exit(r.returncode)


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("url", nargs="?", default=URL_PADRAO, help="URL da série no aniture. Padrão: Os Simpsons")
    ap.add_argument("-t", "--temporadas", help="temporadas, ex.: 1 | 1,3 | 5-7")
    ap.add_argument("-e", "--episodios", help="episódios dentro das temporadas, ex.: 1-5,10")
    ap.add_argument("--ep", help="episódios específicos, ex.: 2x05,3x01-3x04")
    ap.add_argument("-d", "--destino", help="pasta dos MP4. Padrão: scripts/aniture/output/<slug>/")
    ap.add_argument("--workers", type=int, help="downloads simultâneos no passo 3. Padrão: 3")
    ap.add_argument("--pausa", type=float,
                    help="segundos entre páginas de episódio no passo 2. Padrão: 3 (0 desliga)")
    ap.add_argument("--sem-lista", action="store_true",
                    help="pula o passo 1 e usa a lista de episódios já salva")
    ap.add_argument("--sem-download", action="store_true", help="para depois do passo 2 (não baixa)")
    args = ap.parse_args()

    # valida a seleção agora, para não descobrir o erro depois de abrir o navegador
    try:
        if args.temporadas:
            rv._parse_numeros(args.temporadas)
        if args.episodios:
            rv._parse_numeros(args.episodios)
        if args.ep:
            rv._parse_eps(args.ep)
    except argparse.ArgumentTypeError as e:
        ap.error(str(e))

    slug = urlparse(args.url).path.rstrip("/").split("/")[-1] or "serie"
    links = PASTA_OUTPUT / f"{slug}-links.txt"
    videos_json = PASTA_OUTPUT / f"{slug}-videos.json"

    selecao: list[str] = []
    if args.temporadas:
        selecao += ["-t", args.temporadas]
    if args.episodios:
        selecao += ["-e", args.episodios]
    if args.ep:
        selecao += ["--ep", args.ep]

    inicio = time.time()
    desc = " ".join(selecao) or "série inteira"
    print(f"Série: {slug}  |  Seleção: {desc}", file=sys.stderr)

    if args.sem_lista and links.exists():
        print(f"\nPasso 1 pulado: usando {links}", file=sys.stderr)
    else:
        rodar("Passo 1/3: listando episódios", "scrap_aniture.py", [args.url])

    pausa = [] if args.pausa is None else ["--pausa", str(args.pausa)]
    rodar("Passo 2/3: resolvendo URLs dos vídeos", "resolver_videos_aniture.py", [str(links), *selecao, *pausa])

    if args.sem_download:
        print(f"\nPronto (sem download). URLs em {videos_json}", file=sys.stderr)
        return 0

    extra: list[str] = []
    if args.destino:
        extra += ["-d", args.destino]
    if args.workers:
        extra += ["--workers", str(args.workers)]
    rodar("Passo 3/3: baixando vídeos", "baixar_videos_aniture.py", [str(videos_json), *selecao, *extra])

    minutos = (time.time() - inicio) / 60
    destino = args.destino or PASTA_OUTPUT / slug
    print(f"\nTudo pronto em {minutos:.1f} min. Vídeos em {destino}", file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())

"""
Scraper de episódios do aniture-pt.com.br.

Abre a página de uma série (ex.: Os Simpsons) e extrai o link de todos os
episódios de todas as temporadas.

O site fica atrás do Cloudflare, então requests/curl comuns recebem 403.
Por isso usamos o Playwright com o Google Chrome instalado (janela visível),
que passa pelo desafio "Just a moment..." sozinho em poucos segundos.

Dependências:
    python -m pip install playwright beautifulsoup4

Uso:
    python scripts/aniture/scrap_aniture.py
    python scripts/aniture/scrap_aniture.py https://aniture-pt.com.br/animes-e-desenhos/os-simpsons/

Saída (em scripts/aniture/output/):
    <slug>-episodios.json   episódios agrupados por temporada
    <slug>-links.txt        só os links, um por linha (entrada do passo 2)
"""

from __future__ import annotations

import argparse
import json
import re
import sys
import tempfile
import time
from pathlib import Path
from urllib.parse import urlparse

from bs4 import BeautifulSoup
from playwright.sync_api import sync_playwright

PASTA_OUTPUT = Path(__file__).resolve().parent / "output"
URL_PADRAO = "https://aniture-pt.com.br/animes-e-desenhos/os-simpsons/"


def baixar_html(url: str, timeout_s: int = 60) -> str:
    """Abre a página no Chrome real e espera o Cloudflare liberar."""
    perfil = Path(tempfile.gettempdir()) / "aniture-chrome-profile"
    with sync_playwright() as p:
        ctx = p.chromium.launch_persistent_context(
            str(perfil),
            channel="chrome",
            headless=False,  # headless costuma ser barrado pelo Cloudflare
            args=["--disable-blink-features=AutomationControlled"],
            ignore_default_args=["--enable-automation"],
        )
        try:
            page = ctx.pages[0] if ctx.pages else ctx.new_page()
            page.goto(url, wait_until="domcontentloaded")

            inicio = time.time()
            while time.time() - inicio < timeout_s:
                try:
                    page = ctx.pages[-1]
                    if page.query_selector("#seasons .se-c"):
                        break
                except Exception:
                    pass  # a página recarrega durante o desafio
                time.sleep(1)
            else:
                raise RuntimeError(
                    "Tempo esgotado esperando a lista de temporadas "
                    "(desafio do Cloudflare não liberou?)"
                )

            time.sleep(1)
            return page.content()
        finally:
            ctx.close()


def extrair_episodios(html: str) -> list[dict]:
    soup = BeautifulSoup(html, "html.parser")
    episodios: list[dict] = []

    for bloco in soup.select("#seasons .se-c"):
        num_temp_el = bloco.select_one(".se-q .se-t")
        num_temp = int(num_temp_el.get_text(strip=True)) if num_temp_el else None

        for li in bloco.select("ul.episodios li"):
            a = li.select_one(".episodiotitle a[href]")
            if not a:
                continue

            temporada, episodio = num_temp, None
            numerando = li.select_one(".numerando")
            if numerando:
                m = re.match(r"\s*(\d+)\s*-\s*(\d+)", numerando.get_text())
                if m:
                    temporada, episodio = int(m.group(1)), int(m.group(2))

            data = li.select_one(".episodiotitle .date")
            img = li.select_one(".imagen img")
            episodios.append(
                {
                    "temporada": temporada,
                    "episodio": episodio,
                    "titulo": a.get_text(strip=True),
                    "url": a["href"],
                    "data": data.get_text(strip=True) if data else None,
                    "imagem": img.get("src") if img else None,
                }
            )

    return episodios


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("url", nargs="?", default=URL_PADRAO, help="URL da série no aniture")
    ap.add_argument("-o", "--saida", help="arquivo JSON de saída (padrão: scripts/aniture/output/<slug>-episodios.json)")
    ap.add_argument("--txt", help="arquivo com só os links (padrão: scripts/aniture/output/<slug>-links.txt)")
    args = ap.parse_args()

    slug = urlparse(args.url).path.rstrip("/").split("/")[-1] or "serie"
    PASTA_OUTPUT.mkdir(parents=True, exist_ok=True)
    saida = Path(args.saida) if args.saida else PASTA_OUTPUT / f"{slug}-episodios.json"
    saida_txt = Path(args.txt) if args.txt else PASTA_OUTPUT / f"{slug}-links.txt"

    print(f"Abrindo {args.url} ...", file=sys.stderr)
    html = baixar_html(args.url)
    episodios = extrair_episodios(html)

    if not episodios:
        print("Nenhum episódio encontrado.", file=sys.stderr)
        return 1

    temporadas: dict[int, list[dict]] = {}
    for ep in episodios:
        temporadas.setdefault(ep["temporada"], []).append(ep)

    resultado = {
        "serie": slug,
        "url": args.url,
        "total_temporadas": len(temporadas),
        "total_episodios": len(episodios),
        "temporadas": [
            {"temporada": t, "episodios": eps} for t, eps in sorted(temporadas.items(), key=lambda kv: kv[0] or 0)
        ],
    }
    saida.write_text(json.dumps(resultado, ensure_ascii=False, indent=2), encoding="utf-8")

    saida_txt.write_text("\n".join(ep["url"] for ep in episodios) + "\n", encoding="utf-8")

    for t, eps in sorted(temporadas.items(), key=lambda kv: kv[0] or 0):
        print(f"Temporada {t}: {len(eps)} episódios", file=sys.stderr)
    print(f"\nTotal: {len(episodios)} episódios em {len(temporadas)} temporadas -> {saida}", file=sys.stderr)
    print(f"Links: {saida_txt}", file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())

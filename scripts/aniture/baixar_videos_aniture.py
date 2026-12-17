"""
Passo 3: pega o <nome>-videos.json gerado pelo resolver_videos_aniture.py e
baixa os MP4 dos episódios.

- Salva como SSxEE.mp4 (ex.: 01x05.mp4), mesmo padrão da pasta videos/ do app,
  por padrão em scripts/aniture/output/<nome>/.
- Nunca sobrescreve um vídeo completo; download interrompido continua de onde
  parou (arquivo .part).
- Os links do googlevideo expiram e são presos ao IP/User-Agent. Se o link do
  JSON já expirou (ou der 403), o script resolve de novo pelo player do Blogger
  salvo no JSON, sem abrir navegador, sempre na melhor qualidade.

Dependências:
    python -m pip install requests

Uso:
    python scripts/aniture/baixar_videos_aniture.py os-simpsons-videos.json
    python scripts/aniture/baixar_videos_aniture.py os-simpsons-videos.json -t 1 -e 1-5
    python scripts/aniture/baixar_videos_aniture.py os-simpsons-videos.json --ep 2x05,3x01-3x04
    python scripts/aniture/baixar_videos_aniture.py os-simpsons-videos.json -d C:/Videos/Simpsons

    Um nome de arquivo sem pasta é procurado em scripts/aniture/output/.
    Seleção igual à do passo 2: -t temporadas, -e episódios, --ep específicos.
"""

from __future__ import annotations

import argparse
import json
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timedelta
from pathlib import Path

import requests

sys.path.insert(0, str(Path(__file__).resolve().parent))
import resolver_videos_aniture as rv  # noqa: E402  (reaproveita resolver e seletores)

PASTA_OUTPUT = rv.PASTA_OUTPUT
MARGEM_EXPIRACAO = timedelta(minutes=10)
_print_lock = threading.Lock()


def log(msg: str, fim: str = "\n") -> None:
    with _print_lock:
        print(msg, end=fim, file=sys.stderr, flush=True)


def _mb(n: float) -> str:
    return f"{n / 1024 / 1024:.0f} MB"


def _expirado(item: dict) -> bool:
    exp = item.get("expira_em")
    if not exp or not item.get("video_url"):
        return True
    try:
        return datetime.fromisoformat(exp) - MARGEM_EXPIRACAO < datetime.now().astimezone()
    except ValueError:
        return True


def _reresolver(session: requests.Session, item: dict) -> None:
    """Pega links novos pelo player do Blogger e escolhe a melhor qualidade."""
    todos: dict[str, str] = {}
    for emb in item.get("embeds") or []:
        if "blogger.com/video" not in emb["embed"]:
            continue
        try:
            for q, url in rv.resolver_blogger(session, emb["embed"]).items():
                todos.setdefault(q, url)
        except Exception as e:
            log(f"  aviso: falha ao resolver {emb['embed'][:60]}...: {e}")
    if not todos:
        raise RuntimeError("não consegui um link novo (sem player do Blogger ou vídeo indisponível)")
    q, url = rv._melhor(todos)
    item.update(
        videos=dict(sorted(todos.items(), key=lambda kv: -rv._altura(kv[0]))),
        video_url=url, qualidade=q, expira_em=rv._expira_em(url),
    )
    item.pop("erro", None)


TAMANHO_PEDACO = 10 * 1024 * 1024  # pedaços pequenos: o googlevideo limita conexões longas a ~300 KB/s


def _pedaco(session: requests.Session, item: dict, inicio: int, fim: int | None, rotulo: str,
            renovacoes: list[int]) -> requests.Response:
    """Pede um intervalo de bytes; renova o link se recusado e repete em falhas de rede."""
    faixa = f"bytes={inicio}-{'' if fim is None else fim}"
    for tentativa in range(1, 6):
        try:
            r = session.get(item["video_url"], headers={"Range": faixa}, timeout=(15, 60))
        except requests.RequestException as e:
            if tentativa == 5:
                raise
            log(f"  {rotulo}: falha de rede ({e.__class__.__name__}), tentando de novo...")
            time.sleep(2 * tentativa)
            continue
        if r.status_code in (403, 410) and renovacoes[0] < 2:
            renovacoes[0] += 1
            log(f"  {rotulo}: link recusado ({r.status_code}), resolvendo de novo...")
            _reresolver(session, item)
            continue
        if r.status_code >= 500 and tentativa < 5:
            time.sleep(2 * tentativa)
            continue
        return r
    return r


def baixar(session: requests.Session, item: dict, destino: Path, progresso: bool) -> str:
    rotulo = destino.stem
    if destino.exists():
        return "já existe"

    if _expirado(item):
        _reresolver(session, item)

    parcial = destino.with_suffix(destino.suffix + ".part")
    pos = parcial.stat().st_size if parcial.exists() else 0
    renovacoes = [0]
    total: int | None = None
    inicio_t, inicio_pos, ultimo = time.time(), pos, 0.0

    with open(parcial, "ab") as f:
        while total is None or pos < total:
            fim = pos + TAMANHO_PEDACO - 1
            if total is not None:
                fim = min(fim, total - 1)
            r = _pedaco(session, item, pos, fim, rotulo, renovacoes)

            if r.status_code == 416 and pos > 0:  # .part já está completo
                break
            r.raise_for_status()
            if r.status_code == 200:  # servidor ignorou o Range: veio o arquivo inteiro
                f.seek(0)
                f.truncate()
                f.write(r.content)
                pos = total = f.tell()
                break

            if total is None:
                cr = r.headers.get("Content-Range", "")
                total = int(cr.rsplit("/", 1)[-1]) if "/" in cr and not cr.endswith("*") else None
                log(f"  {rotulo}: baixando {item.get('qualidade', '?')} ({_mb(total) if total else '? MB'})"
                    + (f", continuando de {_mb(pos)}" if pos else ""))
            if not r.content:
                break
            f.write(r.content)
            pos += len(r.content)
            if total is None and len(r.content) < TAMANHO_PEDACO:
                total = pos

            if progresso and total and time.time() - ultimo > 0.5:
                ultimo = time.time()
                vel = (pos - inicio_pos) / max(ultimo - inicio_t, 0.001)
                log(f"\r  {rotulo}: {pos * 100 / total:5.1f}%  {_mb(pos)}/{_mb(total)}"
                    f"  {vel / 1024 / 1024:.1f} MB/s   ", fim="")
    if progresso and total:
        log("")
    if total and pos < total:
        raise RuntimeError(f"download incompleto ({_mb(pos)} de {_mb(total)}); rode de novo para continuar")

    parcial.replace(destino)
    seg = max(time.time() - inicio_t, 0.001)
    return f"ok ({item.get('qualidade')}, {_mb(destino.stat().st_size)}, {(pos - inicio_pos) / seg / 1024 / 1024:.1f} MB/s)"


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("videos_json", help="o <nome>-videos.json do passo 2")
    ap.add_argument("-d", "--destino", help="pasta dos MP4 (padrão: scripts/aniture/output/<nome>/)")
    ap.add_argument("-t", "--temporadas", type=rv._parse_numeros, help="temporadas, ex.: 1 | 1,3 | 5-7")
    ap.add_argument("-e", "--episodios", type=rv._parse_numeros, help="episódios dentro das temporadas, ex.: 1-5,10")
    ap.add_argument("--ep", type=rv._parse_eps, help="episódios específicos, ex.: 2x05,3x01-3x04")
    ap.add_argument("--workers", type=int, default=3, help="downloads simultâneos. Padrão: 3")
    args = ap.parse_args()

    arq = Path(args.videos_json)
    if not arq.exists() and arq.parent == Path(".") and (PASTA_OUTPUT / arq.name).exists():
        arq = PASTA_OUTPUT / arq.name
    dados = json.loads(arq.read_text(encoding="utf-8"))
    itens: list[dict] = dados.get("episodios", [])

    nome = arq.stem.removesuffix("-videos")
    pasta = Path(args.destino) if args.destino else PASTA_OUTPUT / nome
    pasta.mkdir(parents=True, exist_ok=True)

    if args.temporadas or args.episodios or args.ep:
        def escolhido(it: dict) -> bool:
            t, e = it.get("temporada"), it.get("episodio")
            if args.ep and (t, e) in args.ep:
                return True
            if not (args.temporadas or args.episodios):
                return False
            return (not args.temporadas or t in args.temporadas) and (not args.episodios or e in args.episodios)
        itens = [it for it in itens if escolhido(it)]

    sem_numero = [it for it in itens if it.get("temporada") is None or it.get("episodio") is None]
    itens = [it for it in itens if it not in sem_numero]
    if not itens:
        print("Nenhum episódio selecionado no JSON (rode o passo 2 para eles antes).", file=sys.stderr)
        return 1

    session = requests.Session()
    # o link do googlevideo só vale com o MESMO User-Agent usado para resolvê-lo
    session.headers["User-Agent"] = dados.get("user_agent") or rv.USER_AGENT_PADRAO

    print(f"Baixando {len(itens)} episódio(s) para {pasta}", file=sys.stderr)
    resultados: dict[str, str] = {}
    progresso = args.workers == 1

    def tarefa(it: dict) -> tuple[dict, str]:
        destino = pasta / f"{it['temporada']:02d}x{it['episodio']:02d}.mp4"
        try:
            return it, baixar(session, it, destino, progresso)
        except Exception as e:
            return it, f"ERRO: {e}"

    try:
        with ThreadPoolExecutor(max_workers=max(1, args.workers)) as ex:
            futs = [ex.submit(tarefa, it) for it in itens]
            for i, fut in enumerate(as_completed(futs), 1):
                it, status = fut.result()
                rot = f"{it['temporada']:02d}x{it['episodio']:02d}"
                resultados[rot] = status
                log(f"[{i}/{len(itens)}] {rot}: {status}")
    except KeyboardInterrupt:
        log("\nInterrompido. Rode de novo para continuar de onde parou.")
        return 130
    finally:
        # guarda os links renovados no JSON para a próxima vez
        arq.write_text(json.dumps(dados, ensure_ascii=False, indent=2), encoding="utf-8")

    erros = {k: v for k, v in resultados.items() if v.startswith("ERRO")}
    ok = len(resultados) - len(erros)
    print(f"\n{ok}/{len(resultados)} prontos em {pasta}", file=sys.stderr)
    if sem_numero:
        print(f"{len(sem_numero)} ignorado(s) por não ter temporada/episódio no nome.", file=sys.stderr)
    if erros:
        print(f"{len(erros)} com erro:", file=sys.stderr)
        for k, v in sorted(erros.items()):
            print(f"  {k}: {v}", file=sys.stderr)
    return 0 if not erros else 1


if __name__ == "__main__":
    sys.exit(main())

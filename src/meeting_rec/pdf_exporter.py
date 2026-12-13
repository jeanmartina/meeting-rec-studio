"""Render local Markdown summaries to shareable, paginated PDFs."""

from __future__ import annotations

import html
import os
import sys
import tempfile
from pathlib import Path

from ai_summarizer import SUMMARY_SUFFIX, split_summary
import config_utils as cu

CSS = """
@page {
    size: A4; margin: 17mm 18mm 20mm;
    @bottom-right { content: "Página " counter(page) " de " counter(pages);
                    color: #527066; font-size: 9pt; }
}
body { color: #253a31; font: 10.5pt/1.55 "DejaVu Sans", sans-serif; overflow-wrap: anywhere; }
header { background: #eaf2ed; border-left: 5pt solid #317658; padding: 12pt 16pt;
         margin-bottom: 18pt; break-inside: avoid; }
header p { margin: 3pt 0; color: #34584a; }
h1, h2, h3, h4 { line-height: 1.22; break-after: avoid; color: #174f3c; }
h1 { font-size: 22pt; margin: 0 0 8pt; }
h2 { font-size: 16pt; border-bottom: 1pt solid #dce8df; padding-bottom: 4pt; }
h3 { font-size: 13pt; margin-bottom: 3pt; }
p, li { orphans: 2; widows: 2; }
table { border-collapse: collapse; width: 100%; table-layout: fixed; margin: 9pt 0; }
tr { break-inside: avoid; }
th, td { border: 1px solid #cbdad1; padding: 6pt 7pt; text-align: left; }
th { background: #eaf2ed; }
hr { border: 0; border-top: 1px solid #cbdad1; margin: 20pt 0; }
"""


def resolve_summary(path: Path) -> Path:
    path = path.expanduser().resolve()
    if path.name.endswith(SUMMARY_SUFFIX):
        return path
    stem = path.stem if path.is_file() else path.name
    candidate = path.with_name(stem + SUMMARY_SUFFIX)
    if candidate.is_file() or path.is_file():
        return candidate
    in_library = Path(cu.load_config()["output_dir"]).expanduser() / candidate.name
    return in_library if in_library.is_file() else candidate


def export_pdf(path: Path, section: str = "all", output: Path | None = None) -> Path:
    from markdown_it import MarkdownIt
    from weasyprint import HTML
    from weasyprint.urls import URLFetchingError

    path = resolve_summary(path)
    if section not in {"all", "pt", "original"}:
        raise ValueError("Selecione Português, Idioma Original ou Ambos.")
    metadata, pt, original = split_summary(path.read_text(encoding="utf-8"))
    if section == "original" and not original:
        raise ValueError("O resumo não tem versão no idioma original.")
    body = original if section == "original" else pt
    if section == "all" and original:
        body += "\n\n---\n\n" + original
    title = html.escape(metadata.get("Título") or path.name.removesuffix(SUMMARY_SUFFIX))
    fields = "".join(f"<p><strong>{key}</strong> · {html.escape(metadata[key])}</p>"
                     for key in ("Data", "Duração", "Idioma(s) da reunião", "Template") if metadata.get(key))
    renderer = MarkdownIt("commonmark", {"html": False}).enable("table").disable("image")
    document = (
        f'<!doctype html><html lang="pt-BR"><meta charset="utf-8"><title>{title}</title>'
        f'<style>{CSS}</style><header><h1>{title}</h1>{fields}</header>{renderer.render(body)}</html>'
    )

    def deny_url(url):
        raise URLFetchingError("Recursos externos desativados.")

    output = (output or path.with_suffix(".pdf")).expanduser().resolve()
    if output == path or output.suffix.lower() != ".pdf":
        raise ValueError("Escolha um arquivo de saída .pdf diferente do resumo.")
    with tempfile.NamedTemporaryFile(dir=output.parent, suffix=".pdf", delete=False) as handle:
        temporary = Path(handle.name)
    try:
        HTML(string=document, url_fetcher=deny_url).write_pdf(temporary)
        os.replace(temporary, output)
    finally:
        temporary.unlink(missing_ok=True)
    return output


def main() -> int:
    import argparse

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("path", type=Path)
    parser.add_argument("--section", choices=["all", "pt", "original"], default="all")
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    try:
        print(export_pdf(args.path, args.section, args.output))
    except (OSError, ValueError, ImportError) as exc:
        print(str(exc), file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

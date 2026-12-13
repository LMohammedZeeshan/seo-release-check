"""Try the checker against three realistic regressions in temporary builds."""

from pathlib import Path
from tempfile import TemporaryDirectory

from seo_release_check import main


def write_page(build, name, metadata):
    destination = build / name
    destination.parent.mkdir(parents=True, exist_ok=True)
    destination.write_text(
        f"<!doctype html><html><head><title>Example</title>{metadata}</head><body></body></html>",
        encoding="utf-8",
    )


with TemporaryDirectory() as temporary:
    baseline = Path(temporary) / "published"
    candidate = Path(temporary) / "proposed"
    write_page(baseline, "index.html", '<meta name="description" content="Example docs">')
    write_page(candidate, "index.html", "")
    write_page(baseline, "pricing/index.html", '<link rel="canonical" href="/pricing/">')
    write_page(candidate, "pricing/index.html", '<meta name="robots" content="noindex">')
    write_page(baseline, "downloads/index.html", "")
    raise SystemExit(main([str(baseline), str(candidate), "--site-url", "https://example.com/", "--fail-on", "never"]))

"""Compare search-facing metadata in two static HTML builds."""

import argparse
import html
import json
import os
import sys
from dataclasses import asdict, dataclass
from fnmatch import fnmatchcase
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import quote, urljoin, urlsplit, urlunsplit


@dataclass(frozen=True)
class Page:
    title: str = ""
    description: str = ""
    noindex: bool = False
    canonical_urls: tuple[str, ...] = ()
    invalid_canonical: bool = False


@dataclass(frozen=True)
class Finding:
    route: str
    severity: str
    code: str
    message: str


@dataclass(frozen=True)
class Report:
    baseline_pages: int
    candidate_pages: int
    findings: tuple[Finding, ...]


class MetadataParser(HTMLParser):
    ignored_tags = {"template", "noscript", "svg", "math"}

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.head_finished = False
        self.ignored: list[str] = []
        self.title_parts: list[str] = []
        self.title = ""
        self.reading_title = False
        self.description = ""
        self.noindex = False
        self.base_href: str | None = None
        self.canonical_hrefs: list[str] = []

    def handle_starttag(self, tag, attributes):
        if tag in self.ignored_tags:
            self.ignored.append(tag)
        if self.ignored:
            return
        if tag == "body":
            self.head_finished = True
        attrs = {key: value or "" for key, value in reversed(attributes)}
        if tag == "meta":
            name = attrs.get("name", "").strip().lower()
            content = attrs.get("content", "")
            if name in {"robots", "googlebot"}:
                directives = {token.strip().lower() for token in content.split(",")}
                self.noindex |= bool(directives & {"noindex", "none"})
            if name == "description" and not self.head_finished and not self.description:
                self.description = " ".join(content.split())
        if self.head_finished:
            return
        if tag == "title" and not self.title:
            self.reading_title = True
            self.title_parts.clear()
        if tag == "link" and "canonical" in attrs.get("rel", "").lower().split():
            self.canonical_hrefs.append(attrs.get("href", ""))
        if tag == "base" and self.base_href is None and "href" in attrs:
            self.base_href = attrs["href"]

    def handle_endtag(self, tag):
        if self.ignored:
            if tag == self.ignored[-1]:
                self.ignored.pop()
            return
        if tag == "head":
            self.head_finished = True
        if tag == "title" and self.reading_title:
            self.title = " ".join("".join(self.title_parts).split())
            self.reading_title = False

    def handle_data(self, data):
        if self.reading_title and not self.ignored:
            self.title_parts.append(data)

    def result(self, page_url: str) -> Page:
        base = resolve_http_url(page_url, self.base_href or "") or page_url
        resolved = [resolve_http_url(base, href) for href in self.canonical_hrefs]
        return Page(
            title=self.title,
            description=self.description,
            noindex=self.noindex,
            canonical_urls=tuple(sorted({url for url in resolved if url is not None})),
            invalid_canonical=None in resolved,
        )


def resolve_http_url(base: str, href: str) -> str | None:
    href = href.strip()
    if not href or "\\" in href or any(char.isspace() or ord(char) < 32 for char in href):
        return None
    try:
        reference = urlsplit(href)
        if reference.scheme and not reference.netloc:
            return None
        parts = urlsplit(urljoin(base, href))
        if parts.scheme not in {"http", "https"} or not parts.hostname or parts.username is not None:
            return None
        hostname = parts.hostname.lower()
        host = f"[{hostname}]" if ":" in hostname else hostname.encode("idna").decode("ascii")
        port = parts.port
        default_port = 443 if parts.scheme == "https" else 80
        if port is not None and port != default_port:
            host = f"{host}:{port}"
        path = quote(parts.path or "/", safe="/%:@!$&'()*+,;=")
        query = quote(parts.query, safe="/?%:@!$&'()*+,;=")
        return urlunsplit((parts.scheme, host, path, query, ""))
    except ValueError:
        return None


def site_base(site_url: str) -> str:
    normalized = resolve_http_url("", site_url)
    if normalized is None or "?" in site_url or "#" in site_url:
        raise ValueError("--site-url must be an absolute HTTP(S) URL without a query or fragment.")
    return normalized.rstrip("/") + "/"


def html_route(relative_path: Path) -> str:
    if relative_path.name == "index.html":
        parent = relative_path.parent.as_posix()
        return "/" if parent == "." else f"/{quote(parent, safe='/')}/"
    return f"/{quote(relative_path.as_posix(), safe='/')}"


def raise_scan_error(error: OSError):
    raise error


def scan(root: Path, base: str, excludes: tuple[str, ...]) -> dict[str, Page]:
    if not root.is_dir():
        raise ValueError(f"Build directory does not exist: {root}")
    pages: dict[str, Page] = {}
    for directory, _, filenames in os.walk(root, followlinks=False, onerror=raise_scan_error):
        for filename in filenames:
            path = Path(directory) / filename
            if path.suffix.lower() not in {".html", ".htm"} or path.is_symlink() or not path.is_file():
                continue
            route = html_route(path.relative_to(root))
            if any(fnmatchcase(route, pattern) for pattern in excludes):
                continue
            try:
                source = path.read_text(encoding="utf-8-sig")
            except UnicodeError as error:
                raise ValueError(f"Expected UTF-8 HTML in {path}.") from error
            parser = MetadataParser()
            try:
                parser.feed(source)
                parser.close()
            except (AssertionError, ValueError) as error:
                raise ValueError(f"Could not parse HTML in {path}: {error}") from error
            pages[route] = parser.result(urljoin(base, route.removeprefix("/")))
    if not pages:
        raise ValueError(f"No HTML pages matched in {root}. Check the build path and exclusions.")
    return pages


def compare_page(route: str, old: Page | None, new: Page | None, site_origin: str) -> list[Finding]:
    findings: list[Finding] = []

    def add(severity: str, code: str, message: str):
        findings.append(Finding(route, severity, code, message))

    if new is None:
        if old and not old.noindex:
            add("error", "PAGE_REMOVED", "Page is missing from the candidate build. Check the production route or redirect.")
        return findings
    if new.noindex:
        if old and not old.noindex:
            add("error", "NOINDEX_ADDED", "A robots or googlebot meta tag now tells Google not to index this page.")
        return findings

    previous = old if old and not old.noindex else None
    if not new.title and (previous is None or previous.title):
        add("warning", "TITLE_MISSING", "The page has no nonempty HTML title.")
    if previous and previous.description and not new.description:
        add("warning", "DESCRIPTION_REMOVED", "The candidate build drops the page's meta description.")

    old_targets = previous.canonical_urls if previous else ()
    new_targets = new.canonical_urls
    if new.invalid_canonical and (previous is None or not previous.invalid_canonical):
        add("error", "CANONICAL_INVALID", "A canonical link has an empty or invalid HTTP(S) destination.")
    if len(new_targets) > 1 and (old_targets != new_targets or previous is None):
        add("error", "CANONICAL_CONFLICT", "The page declares multiple different canonical destinations.")
    if len(old_targets) == 1 and not new_targets and not new.invalid_canonical:
        add("warning", "CANONICAL_REMOVED", "The candidate build drops the declared canonical URL.")
    if len(new_targets) == 1 and old_targets != new_targets:
        new_target = new_targets[0]
        if len(old_targets) == 1 and origin(old_targets[0]) == site_origin and origin(new_target) != site_origin:
            add("error", "CANONICAL_ORIGIN_CHANGED", "The canonical moved from the configured site to a different origin.")
        elif len(old_targets) == 1:
            add("warning", "CANONICAL_CHANGED", f"Canonical changed from {old_targets[0]} to {new_target}.")
        elif not old_targets and origin(new_target) != site_origin:
            add("warning", "EXTERNAL_CANONICAL_ADDED", f"The canonical points outside the configured site: {new_target}.")
    return findings


def origin(url: str) -> str:
    parts = urlsplit(url)
    return f"{parts.scheme}://{parts.netloc}"


def compare_builds(baseline: Path, candidate: Path, site_url: str, excludes: tuple[str, ...] = ()) -> Report:
    base = site_base(site_url)
    before, after = scan(baseline, base, excludes), scan(candidate, base, excludes)
    findings: list[Finding] = []
    site_origin = origin(base)
    for route in sorted(before.keys() | after.keys()):
        findings.extend(compare_page(route, before.get(route), after.get(route), site_origin))
    findings.sort(key=lambda finding: (finding.severity != "error", finding.route, finding.code))
    return Report(len(before), len(after), tuple(findings))


def markdown_cell(value: str) -> str:
    escaped = html.escape(value).replace("|", "&#124;")
    return escaped.replace("[", "&#91;").replace("]", "&#93;").replace("`", "&#96;")


def render(report: Report, output_format: str) -> str:
    if output_format == "json":
        return json.dumps(asdict(report), indent=2)
    errors = sum(finding.severity == "error" for finding in report.findings)
    warnings = len(report.findings) - errors
    summary = f"Compared {report.baseline_pages} baseline and {report.candidate_pages} candidate pages. Errors: {errors}. Warnings: {warnings}."
    if output_format == "markdown":
        lines = ["## SEO Release Check", "", summary]
        if report.findings:
            lines.extend(["", "| Severity | Route | Check | Finding |", "| --- | --- | --- | --- |"])
            for item in report.findings:
                cells = map(markdown_cell, (item.severity, item.route, item.code, item.message))
                lines.append("| " + " | ".join(cells) + " |")
        return "\n".join(lines)
    return "\n".join([summary, *(f"{item.severity.upper()} {item.route} [{item.code}] {item.message}" for item in report.findings)])


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("baseline", type=Path, help="Directory containing the known-good HTML build")
    parser.add_argument("candidate", type=Path, help="Directory containing the proposed HTML build")
    parser.add_argument("--site-url", required=True, help="Production base URL, including any hosting subpath")
    parser.add_argument("--exclude", action="append", default=[], metavar="ROUTE_GLOB", help="Exclude a route or glob from both builds; repeat as needed")
    parser.add_argument("--format", choices=("text", "json", "markdown"), default="text")
    parser.add_argument("--fail-on", choices=("error", "warning", "never"), default="error", help="Exit 1 at this severity or higher")
    args = parser.parse_args(argv)
    try:
        report = compare_builds(args.baseline, args.candidate, args.site_url, tuple(args.exclude))
    except (OSError, ValueError) as error:
        print(f"seo-release-check: {error}", file=sys.stderr)
        return 2
    print(render(report, args.format))
    return int(any(args.fail_on == "warning" or args.fail_on == item.severity for item in report.findings))


if __name__ == "__main__":
    sys.exit(main())

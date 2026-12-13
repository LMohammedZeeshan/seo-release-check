# SEO Release Check

SEO Release Check compares a known-good static HTML build with a candidate build. It catches search-facing changes before deployment, including a staging `noindex` tag leaking into production, a canonical switching to another origin, or a published page missing from the new build.

## Try it

Use Python 3.10 or later. The checker has no runtime dependencies and runs without network access.

```sh
python demo.py
```

```text
Compared 3 baseline and 2 candidate pages. Errors: 2. Warnings: 1.
ERROR /downloads/ [PAGE_REMOVED] Page is missing from the candidate build. Check the production route or redirect.
ERROR /pricing/ [NOINDEX_ADDED] A robots or googlebot meta tag now tells Google not to index this page.
WARNING / [DESCRIPTION_REMOVED] The candidate build drops the page's meta description.
```

## Compare your builds

Keep the output from the last successful production build as `baseline/`. Generate the proposed site into `candidate/`, then run the checker from this repository.

```sh
python -m seo_release_check baseline/ candidate/ --site-url https://example.com/docs/ --exclude '/404.html'
```

`--site-url` is the production URL where the build is served. Include the hosting subpath if the site has one. This URL is only used to resolve relative canonicals. Reports identify build-relative routes, so `guide/index.html` maps to `/guide/` even when hosted at `/docs/guide/`. Repeat `--exclude` to omit intentional changes or routes such as `'/drafts/*'` from both sides.

The checker uses exit code `0` when no finding reaches the configured severity, `1` when a finding does, and `2` for invalid input. The default is `--fail-on error`. Use `--fail-on warning` for a stricter gate or `--fail-on never` for a report-only run. Use `--format json` to consume the report in another tool or `--format markdown` to add it to a CI job summary.

Once your workflow has generated both build directories, this Bash step writes the Markdown report and preserves the release check’s exit code.

```yaml
- name: Check static SEO changes
  shell: bash
  run: |
    result=0
    python -m seo_release_check baseline/ candidate/ \
      --site-url https://example.com/ --format markdown >> "$GITHUB_STEP_SUMMARY" || result=$?
    exit "$result"
```

You can also install the command with `python -m pip install .` and run `seo-release-check --help` from the same environment.

## What gets reported

| Result | Checks |
| --- | --- |
| Error | A previously available page is missing from the candidate build. A page gains a `noindex` directive. A canonical becomes invalid or conflicts with another canonical on the same page. A canonical moves from the configured site to another origin. |
| Warning | A page loses its title, description, or canonical. A new page is missing a title. A canonical changes path or starts pointing to another origin. |

Pages that were already marked `noindex` are excluded from deletion checks, and pages that are still marked `noindex` are excluded from title and canonical checks. Unchanged metadata problems do not create new findings. The scanner reads UTF-8 `.html` and `.htm` files. Route mapping assumes directory indexes use `index.html`.

The report describes HTML build differences. For a deployed site, verify redirects, status codes, HTTP robots headers, `robots.txt`, sitemaps, and JavaScript-rendered metadata independently. Google documents how it reads [robots directives](https://developers.google.com/search/docs/crawling-indexing/robots-meta-tag), uses [canonical URLs](https://developers.google.com/search/docs/crawling-indexing/consolidate-duplicate-urls), and generates [title links](https://developers.google.com/search/docs/appearance/title-link) and [snippets](https://developers.google.com/search/docs/appearance/snippet).

## Tests and feedback

```sh
python -m unittest -v
```

If you find a false positive or missed change, share a small pair of HTML files that reproduces it, the expected result, and your build tool. Remove any private URLs or metadata from the example. The project uses the [MIT License](LICENSE).

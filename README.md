# GH Sitemap Generator

A GitHub Actions workflow that builds a point-in-time report from public GitHub profile data and exports it as Markdown, CSV, JSON, and JSONL.

## Explore the report

- **Website:** [havaianasdestruido.github.io/sitemapping](https://havaianasdestruido.github.io/sitemapping/)
- **Full generated report:** [REPORT.md](REPORT.md)
- **Structured exports:** [`reports/`](reports/)

The website includes a searchable dataset explorer and downloads for all generated categories. The exports are static snapshots; opening the site does not make live GitHub API requests. For a local preview, run `python scripts/preview_server.py`; use `--host 0.0.0.0` in a proxied development environment.

## WebMCP support

The explorer progressively registers five tools through the current imperative WebMCP API (`document.modelContext.registerTool()`) when a compatible browser/runtime makes it available. They cover the report overview, repository search and details, category search, and bounded dataset pages. Tools read only committed public exports; search/page tools may change the visible filter or selection temporarily, but never modify report data. Normal website functionality does not depend on WebMCP support.

Tool results can contain user-authored repository, issue, and commit text, so they are explicitly marked as untrusted. Tool inputs are validated, dataset access is allowlisted, results are bounded, and the site does not expose write actions, GitHub credentials, cross-origin tools, a remote MCP server, or an automatically loaded polyfill. See [the WebMCP tool catalog and security notes](https://havaianasdestruido.github.io/sitemapping/webmcp.html).

WebMCP is an experimental browser API. This site implements the page-scoped tool API; it does not treat the prompts/resources/sampling features of separate WebMCP or MCP-B libraries as part of the browser standard.

## Report categories

The report contains repository, branch, commit, issue, pull request and pull-request commit, fork, stargazer, watcher, contributor, release and release-asset, language, follower, following, and starred-repository records (16 categories). Each category is exported in CSV, JSON, and JSONL form.

## GitHub API usage

The analyzer batches each repository's branch histories, pull requests (including commit counts and samples), watchers, languages, and fork parent into a single GraphQL request. It keeps the existing report limits: for example, up to 20 PRs per state with five commit records each. Only long branch histories or watcher lists need a continuation. REST still supplies contributors and other details, but the analyzer skips issue states, releases, forks, and stargazers when GitHub reports zero for that specific list.

In the offline test with two short branches and 20 PRs, the analyzer makes **two repository requests** (the batch and the contributor list), down from 33 for the same fixture. The workflow logs the actual REST and GraphQL request counts, including retries. Daily and manual runs remain available; pushes to `main` only trigger a scan when the generator, its queries, or the analyzer workflow changes. Analyzer runs do not overlap.

## Generator reliability

The analyzer validates the profile before generating files, uses bounded timeouts and retries for transient failures, and atomically replaces each report/export file. If GitHub signals a rate limit or returns a failed or partial GraphQL batch, collection stops before publishing, leaving the previous snapshot intact. Non-rate-limit REST category failures are summarized in the Actions warnings.

## Star history

<a href="https://www.star-history.com/?repos=havaianasdestruido%2Fsitemapping&type=date&legend=top-left">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="https://api.star-history.com/chart?repos=havaianasdestruido/sitemapping&type=date&theme=dark&legend=top-left" />
    <source media="(prefers-color-scheme: light)" srcset="https://api.star-history.com/chart?repos=havaianasdestruido/sitemapping&type=date&legend=top-left" />
    <img alt="Star History Chart" src="https://api.star-history.com/chart?repos=havaianasdestruido/sitemapping&type=date&legend=top-left" />
  </picture>
</a>

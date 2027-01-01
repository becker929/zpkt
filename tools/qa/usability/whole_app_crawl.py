#!/usr/bin/env python3
"""Wave 4.4: Whole-App Crawl & Dual-Engine Chapman Capture-Recapture Estimator.

Pure Python 3.9+ stdlib (zero pytest, zero third-party deps).

Crawls ALL served routes on a running `zpkt pages` origin:
  - Seed routes: `/`, `/daw/chat`, `/daw/`, `/daw/examples`, `/daw/plans`,
    `/daw/sheet`, `/ask/`, `/rounds/`, `/line/`
  - Plus any `<a href>` internal links discovered on `/`
  - Across mobile (`430x932`) & desktop (`1280x800`), light & dark themes
  - Runs `INSTALL_RUNTIME_HOOKS_JS` + `TAXONOMY_PROBE_JS` + `evaluate_taxonomy(...)`
    on every reachable HTML page (distinguishing intentional 404 unmounted routes
    from genuinely broken HTML pages).

Also provides `estimate_remaining_bugs_capture_recapture(findings_a, findings_b)`:
  - Chapman-modified Lincoln-Petersen estimator:
      N_hat = ((n1 + 1) * (n2 + 1)) / (m + 1) - 1
      Var(N_hat) = ((n1 + 1) * (n2 + 1) * (n1 - m) * (n2 - m)) / ((m + 1)^2 * (m + 2))
      95% CI and remaining estimate = N_hat - |A union B|

Outputs `crawl_report.json` + `crawl_report.md`.
"""

from __future__ import annotations

import argparse
import contextlib
import json
import math
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Iterable
from dataclasses import asdict, dataclass
from html.parser import HTMLParser
from pathlib import Path
from typing import Any

USABILITY_DIR = Path(__file__).resolve().parent
CONTAINER_DIR = USABILITY_DIR.parent / "container"
for _p in (str(USABILITY_DIR), str(CONTAINER_DIR)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from taxonomy_oracles import (  # noqa: E402
    INSTALL_RUNTIME_HOOKS_JS,
    TAXONOMY_PROBE_JS,
    evaluate_taxonomy,
)

DEFAULT_SEED_ROUTES: tuple[str, ...] = (
    "/",
    "/daw/chat",
    "/daw/",
    "/daw/examples",
    "/daw/plans",
    "/daw/sheet",
    "/ask/",
    "/rounds/",
    "/line/",
)

DEFAULT_VIEWPORTS: tuple[dict[str, Any], ...] = (
    {"name": "mobile", "width": 430, "height": 932, "mobile": True},
    {"name": "desktop", "width": 1280, "height": 800, "mobile": False},
)

DEFAULT_THEMES: tuple[str, ...] = ("light", "dark")


# ---- Chapman-Modified Lincoln-Petersen Capture-Recapture -----------------------------------------


@dataclass
class CaptureRecaptureEstimate:
    """Dual-engine Chapman-modified Lincoln-Petersen remaining-bug estimate."""

    n1: int
    n2: int
    overlap_m: int
    union_count: int
    estimated_total_n: float
    variance: float
    std_error: float
    ci_95_low: float
    ci_95_high: float
    estimated_remaining: float
    remaining_ci_95_low: float
    remaining_ci_95_high: float
    only_in_a: int
    only_in_b: int

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def canonicalize_finding_key(item: Any) -> str:
    """Turn a string, finding dict, or TaxonomyFinding-like object into a stable dedupe key."""
    if isinstance(item, str):
        return item.strip()
    if isinstance(item, dict):
        if "id" in item and not any(k in item for k in ("category", "selector")):
            return str(item["id"]).strip()
        route = str(item.get("route") or item.get("page") or "").strip()
        domain = str(item.get("domain") or "").strip().lower()
        category = str(item.get("category") or "").strip().lower()
        selector = str(item.get("selector") or "").strip()
        parts = [p for p in (route, domain, category, selector) if p]
        return "|".join(parts) if parts else json.dumps(item, sort_keys=True)
    # Dataclass / object fallback
    attrs = [
        str(getattr(item, name, "") or "").strip()
        for name in ("route", "domain", "category", "selector")
        if getattr(item, name, None)
    ]
    return "|".join(attrs) if attrs else str(item)


def estimate_remaining_bugs_capture_recapture(
    findings_a: Iterable[Any],
    findings_b: Iterable[Any],
) -> CaptureRecaptureEstimate:
    """Estimate total and remaining bugs from two independent detection engines (Chapman estimator).

    Formula:
      N_hat = ((n1 + 1) * (n2 + 1)) / (m + 1) - 1
      Var(N_hat) = ((n1 + 1) * (n2 + 1) * (n1 - m) * (n2 - m)) / ((m + 1)^2 * (m + 2))
      SE = sqrt(Var(N_hat))
      CI_95 = [max(|A union B|, N_hat - 1.96 * SE), N_hat + 1.96 * SE]
      remaining = max(0, N_hat - |A union B|)
    """
    set_a = {canonicalize_finding_key(x) for x in findings_a if canonicalize_finding_key(x)}
    set_b = {canonicalize_finding_key(x) for x in findings_b if canonicalize_finding_key(x)}
    n1 = len(set_a)
    n2 = len(set_b)
    m = len(set_a & set_b)
    union_count = len(set_a | set_b)

    n_hat = ((n1 + 1) * (n2 + 1)) / (m + 1) - 1.0
    n_hat = max(float(union_count), n_hat)

    numerator = (n1 + 1) * (n2 + 1) * (n1 - m) * (n2 - m)
    denominator = ((m + 1) ** 2) * (m + 2)
    variance = float(numerator) / float(denominator) if denominator > 0 else 0.0
    variance = max(0.0, variance)
    se = math.sqrt(variance)

    ci_low = max(float(union_count), n_hat - 1.96 * se)
    ci_high = max(ci_low, n_hat + 1.96 * se)
    remaining = max(0.0, n_hat - union_count)
    rem_low = max(0.0, ci_low - union_count)
    rem_high = max(0.0, ci_high - union_count)

    return CaptureRecaptureEstimate(
        n1=n1,
        n2=n2,
        overlap_m=m,
        union_count=union_count,
        estimated_total_n=round(n_hat, 3),
        variance=round(variance, 4),
        std_error=round(se, 3),
        ci_95_low=round(ci_low, 3),
        ci_95_high=round(ci_high, 3),
        estimated_remaining=round(remaining, 3),
        remaining_ci_95_low=round(rem_low, 3),
        remaining_ci_95_high=round(rem_high, 3),
        only_in_a=len(set_a - set_b),
        only_in_b=len(set_b - set_a),
    )


# ---- Route Discovery & Classification ------------------------------------------------------------


class _LinkExtractor(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.hrefs: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag.lower() != "a":
            return
        for name, val in attrs:
            if name.lower() == "href" and val:
                self.hrefs.append(val.strip())


def extract_internal_links(html: str, origin: str) -> list[str]:
    """Extract unique internal path routes from `<a href>` tags in an HTML document."""
    parser = _LinkExtractor()
    with contextlib.suppress(Exception):
        parser.feed(html)
    origin_parsed = urllib.parse.urlparse(origin)
    seen: set[str] = set()
    routes: list[str] = []
    for href in parser.hrefs:
        if not href or href.startswith(("#", "javascript:", "mailto:", "tel:")):
            continue
        joined = urllib.parse.urljoin(origin.rstrip("/") + "/", href)
        parsed = urllib.parse.urlparse(joined)
        if parsed.scheme not in ("http", "https") or parsed.netloc != origin_parsed.netloc:
            continue
        path = parsed.path or "/"
        # Skip obvious static asset links
        if any(
            path.lower().endswith(ext)
            for ext in (".css", ".js", ".png", ".jpg", ".svg", ".ico", ".flac", ".wav", ".json")
        ):
            continue
        if path not in seen:
            seen.add(path)
            routes.append(path)
    return routes


def classify_route_response(
    path: str,
    status_code: int,
    content_type: str,
    body: str,
) -> tuple[str, str]:
    """Classify an HTTP response for crawlability, separating intentional 404s from broken HTML.

    Returns `(classification, reason)` where classification is one of:
      - `reachable_html`
      - `intentional_404_unmounted`
      - `broken_html_page`
      - `redirect`
      - `non_html_asset`
      - `network_error`
    """
    ctype = (content_type or "").lower()
    trimmed = (body or "").strip()

    if status_code == 0:
        return "network_error", "Connection failed or timed out"
    if 300 <= status_code < 400:
        return "redirect", f"HTTP {status_code} redirect"
    if status_code == 404:
        # `zpkt pages` returns `404 text/plain "not found"` for unmounted routes (e.g. when Python app is off)
        if "text/plain" in ctype or trimmed.lower() in ("not found", "404 not found", ""):
            return "intentional_404_unmounted", "Unmounted route returned intentional plain-text 404"
        if "text/html" in ctype:
            return "broken_html_page", "Route returned an HTML 404 error page"
        return "intentional_404_unmounted", f"Unmounted route (HTTP 404, {ctype or 'unknown'})"
    if status_code >= 500:
        return "broken_html_page", f"Server error HTTP {status_code} on {path}"
    if 400 <= status_code < 500:
        return "broken_html_page", f"Unexpected client error HTTP {status_code} on {path}"

    # 2xx responses
    if "text/html" in ctype or trimmed.lower().startswith(("<!doctype html", "<html")):
        if len(trimmed) < 20:
            return "broken_html_page", "HTML response body is empty or truncated"
        return "reachable_html", "OK"
    return "non_html_asset", f"Non-HTML content-type: {ctype or 'unknown'}"


def probe_http_route(origin: str, path: str, timeout: float = 8.0) -> dict[str, Any]:
    """Fetch a route over HTTP without following redirects to classify it accurately."""
    url = origin.rstrip("/") + path

    class _NoRedirect(urllib.request.HTTPRedirectHandler):
        def redirect_request(self, req: Any, fp: Any, code: int, msg: str, headers: Any, newurl: str) -> None:
            return None

    opener = urllib.request.build_opener(_NoRedirect)
    req = urllib.request.Request(url, method="GET", headers={"Accept": "text/html,application/xhtml+xml,*/*"})
    t0 = time.monotonic()
    try:
        with opener.open(req, timeout=timeout) as resp:
            status = int(resp.status)
            ctype = str(resp.headers.get("Content-Type") or "")
            body = resp.read(200_000).decode("utf-8", errors="replace")
            location = str(resp.headers.get("Location") or "")
    except urllib.error.HTTPError as exc:
        status = int(exc.code)
        ctype = str(exc.headers.get("Content-Type") or "")
        body = exc.read(64_000).decode("utf-8", errors="replace")
        location = str(exc.headers.get("Location") or "")
    except Exception as exc:
        return {
            "path": path,
            "url": url,
            "status_code": 0,
            "content_type": "",
            "location": "",
            "classification": "network_error",
            "reason": str(exc),
            "duration_ms": round((time.monotonic() - t0) * 1000, 1),
            "body": "",
        }

    classification, reason = classify_route_response(path, status, ctype, body)
    return {
        "path": path,
        "url": url,
        "status_code": status,
        "content_type": ctype,
        "location": location,
        "classification": classification,
        "reason": reason,
        "duration_ms": round((time.monotonic() - t0) * 1000, 1),
        "body": body,
    }


def discover_all_routes(
    origin: str,
    seed_routes: Iterable[str] = DEFAULT_SEED_ROUTES,
    timeout: float = 8.0,
) -> tuple[list[str], list[dict[str, Any]]]:
    """Probe `/` to discover internal links, combine with seed routes, and probe every route."""
    ordered: list[str] = []
    seen: set[str] = set()
    for r in seed_routes:
        if r not in seen:
            seen.add(r)
            ordered.append(r)

    root_probe = probe_http_route(origin, "/", timeout=timeout)
    if root_probe["classification"] == "reachable_html":
        for link in extract_internal_links(root_probe.get("body") or "", origin):
            if link not in seen:
                seen.add(link)
                ordered.append(link)

    probes: list[dict[str, Any]] = []
    for path in ordered:
        probe = root_probe if path == "/" else probe_http_route(origin, path, timeout=timeout)
        probe_clean = {k: v for k, v in probe.items() if k != "body"}
        probes.append(probe_clean)
    return ordered, probes


# ---- CDP Crawl Execution -------------------------------------------------------------------------


@dataclass
class CrawlCellResult:
    """Audit result for one (route, viewport, theme) cell."""

    route: str
    viewport: str
    width: int
    height: int
    theme: str
    passed: bool
    score: float
    finding_count: int
    counts_by_domain: dict[str, int]
    findings: list[dict[str, Any]]
    console_errors: int = 0
    js_exceptions: int = 0
    duration_ms: float = 0.0
    error: str = ""

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def audit_route_in_cdp(
    cdp: Any,
    origin: str,
    route: str,
    viewport: dict[str, Any],
    theme: str,
    settle_s: float = 0.6,
) -> CrawlCellResult:
    """Navigate to `route` under (viewport, theme), run runtime hooks + taxonomy probe, and evaluate."""
    t0 = time.monotonic()
    url = origin.rstrip("/") + route
    try:
        cdp.send(
            "Emulation.setDeviceMetricsOverride",
            {
                "width": int(viewport["width"]),
                "height": int(viewport["height"]),
                "deviceScaleFactor": 1,
                "mobile": bool(viewport.get("mobile", False)),
            },
        )
        cdp.send(
            "Emulation.setEmulatedMedia",
            {"features": [{"name": "prefers-color-scheme", "value": theme}]},
        )
        cdp.exceptions.clear()
        cdp.console_errors.clear()
        cdp.navigate(url)
        time.sleep(settle_s)
        cdp.evaluate(
            f"document.documentElement.setAttribute('data-theme', {json.dumps(theme)})",
            await_promise=False,
        )
        cdp.evaluate(INSTALL_RUNTIME_HOOKS_JS, await_promise=False)
        time.sleep(0.15)
        snapshot = cdp.evaluate(TAXONOMY_PROBE_JS, await_promise=False) or {}
        runtime_data = (
            cdp.evaluate("window.__zpktTaxRuntime ? window.__zpktTaxRuntime.snapshot() : {}", await_promise=False) or {}
        )
        audit = evaluate_taxonomy(
            snapshot,
            runtime_data=runtime_data,
            cdp_exceptions=list(cdp.exceptions),
            cdp_console_errors=list(cdp.console_errors),
        )
        findings_dicts = []
        for f in audit.findings:
            fd = f.to_dict()
            fd["route"] = route
            fd["viewport"] = viewport["name"]
            fd["theme"] = theme
            findings_dicts.append(fd)
        return CrawlCellResult(
            route=route,
            viewport=str(viewport["name"]),
            width=int(viewport["width"]),
            height=int(viewport["height"]),
            theme=theme,
            passed=audit.passed,
            score=audit.score,
            finding_count=len(findings_dicts),
            counts_by_domain=dict(audit.counts_by_domain),
            findings=findings_dicts,
            console_errors=len(cdp.console_errors),
            js_exceptions=len(cdp.exceptions),
            duration_ms=round((time.monotonic() - t0) * 1000, 1),
        )
    except Exception as exc:
        return CrawlCellResult(
            route=route,
            viewport=str(viewport["name"]),
            width=int(viewport["width"]),
            height=int(viewport["height"]),
            theme=theme,
            passed=False,
            score=0.0,
            finding_count=1,
            counts_by_domain={"runtime_resilience": 1},
            findings=[
                {
                    "route": route,
                    "viewport": viewport["name"],
                    "theme": theme,
                    "domain": "runtime_resilience",
                    "category": "crawl_exception",
                    "severity": "high",
                    "selector": "document",
                    "message": str(exc),
                }
            ],
            duration_ms=round((time.monotonic() - t0) * 1000, 1),
            error=str(exc),
        )


def build_crawl_report(
    *,
    origin: str,
    route_probes: list[dict[str, Any]],
    cell_results: list[CrawlCellResult],
    capture_recapture: CaptureRecaptureEstimate | None = None,
) -> dict[str, Any]:
    """Aggregate route classifications, cell audits, unique findings, and optional capture-recapture."""
    reachable = [p["path"] for p in route_probes if p.get("classification") == "reachable_html"]
    intentional_404 = [p["path"] for p in route_probes if p.get("classification") == "intentional_404_unmounted"]
    broken_routes = [
        p["path"] for p in route_probes if p.get("classification") in ("broken_html_page", "network_error")
    ]

    unique_findings: dict[str, dict[str, Any]] = {}
    for cell in cell_results:
        for f in cell.findings:
            key = canonicalize_finding_key(f)
            if key not in unique_findings:
                unique_findings[key] = f

    passed_cells = sum(1 for c in cell_results if c.passed)
    avg_score = round(sum(c.score for c in cell_results) / len(cell_results), 1) if cell_results else 100.0

    report: dict[str, Any] = {
        "generated_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "origin": origin,
        "summary": {
            "routes_probed": len(route_probes),
            "reachable_html_routes": len(reachable),
            "intentional_404_routes": len(intentional_404),
            "broken_routes": len(broken_routes),
            "cells_audited": len(cell_results),
            "cells_passed": passed_cells,
            "avg_score": avg_score,
            "unique_finding_count": len(unique_findings),
        },
        "routes": route_probes,
        "reachable_routes": reachable,
        "intentional_404_routes": intentional_404,
        "broken_routes": broken_routes,
        "cells": [c.to_dict() for c in cell_results],
        "unique_findings": list(unique_findings.values()),
    }
    if capture_recapture is not None:
        report["capture_recapture"] = capture_recapture.to_dict()
    return report


def render_crawl_markdown(report: dict[str, Any]) -> str:
    s = report["summary"]
    lines = [
        "# Whole-App Crawl & Capture-Recapture Report",
        "",
        f"- **Origin**: `{report['origin']}`",
        f"- **Generated**: `{report['generated_at']}`",
        f"- **Routes**: {s['reachable_html_routes']} reachable HTML, {s['intentional_404_routes']} intentional 404 (unmounted), {s['broken_routes']} broken",
        f"- **Audit Cells**: {s['cells_passed']}/{s['cells_audited']} passed (avg score **{s['avg_score']}**), **{s['unique_finding_count']}** unique findings",
        "",
        "## Route Discovery & Classification",
        "",
        "| Route | HTTP | Classification | Reason |",
        "| --- | ---: | --- | --- |",
    ]
    for r in report.get("routes") or []:
        lines.append(f"| `{r['path']}` | {r['status_code']} | `{r['classification']}` | {r['reason']} |")

    if report.get("cells"):
        lines.extend(
            [
                "",
                "## Viewport x Theme Matrix",
                "",
                "| Route | Viewport | Theme | Score | Findings | Status |",
                "| --- | --- | --- | ---: | ---: | --- |",
            ]
        )
        for c in report["cells"]:
            status = "PASS" if c["passed"] else "FAIL"
            lines.append(
                f"| `{c['route']}` | {c['viewport']} ({c['width']}x{c['height']}) | {c['theme']} | "
                f"{c['score']:.1f} | {c['finding_count']} | **{status}** |"
            )

    cr = report.get("capture_recapture")
    if cr:
        lines.extend(
            [
                "",
                "## Dual-Engine Capture-Recapture (Chapman Lincoln-Petersen)",
                "",
                f"- Engine A findings (`n1`): **{cr['n1']}**",
                f"- Engine B findings (`n2`): **{cr['n2']}**",
                f"- Overlap (`m`): **{cr['overlap_m']}**, Union (`|A u B|`): **{cr['union_count']}**",
                f"- Estimated Total Bugs (`N_hat`): **{cr['estimated_total_n']:.2f}** (95% CI: [{cr['ci_95_low']:.2f}, {cr['ci_95_high']:.2f}])",
                f"- Estimated Remaining Bugs: **{cr['estimated_remaining']:.2f}** (95% CI: [{cr['remaining_ci_95_low']:.2f}, {cr['remaining_ci_95_high']:.2f}])",
            ]
        )

    lines.append("")
    return "\n".join(lines)


def write_crawl_reports(report: dict[str, Any], out_dir: Path) -> tuple[Path, Path]:
    out_dir.mkdir(parents=True, exist_ok=True)
    json_path = out_dir / "crawl_report.json"
    md_path = out_dir / "crawl_report.md"
    json_path.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    md_path.write_text(render_crawl_markdown(report), encoding="utf-8")
    return json_path, md_path


def run_whole_app_crawl(
    *,
    origin: str,
    out_dir: Path,
    cdp_port: int | None = 9222,
    seed_routes: Iterable[str] = DEFAULT_SEED_ROUTES,
    viewports: Iterable[dict[str, Any]] = DEFAULT_VIEWPORTS,
    themes: Iterable[str] = DEFAULT_THEMES,
    http_only: bool = False,
    findings_a: Iterable[Any] | None = None,
    findings_b: Iterable[Any] | None = None,
) -> dict[str, Any]:
    """Run whole-app discovery, optional CDP taxonomy crawl, and optional capture-recapture."""
    _, probes = discover_all_routes(origin, seed_routes=seed_routes)
    reachable = [p["path"] for p in probes if p.get("classification") == "reachable_html"]

    cells: list[CrawlCellResult] = []
    if not http_only and cdp_port is not None and reachable:
        from cdp import CDPClient

        cdp = CDPClient(port=cdp_port, timeout=20.0)
        try:
            for route in reachable:
                for vp in viewports:
                    for theme in themes:
                        cells.append(audit_route_in_cdp(cdp, origin, route, vp, theme))
        finally:
            cdp.close()

    cr = None
    if findings_a is not None and findings_b is not None:
        cr = estimate_remaining_bugs_capture_recapture(findings_a, findings_b)

    report = build_crawl_report(origin=origin, route_probes=probes, cell_results=cells, capture_recapture=cr)
    write_crawl_reports(report, out_dir)
    return report


def _load_findings_from_json(path: Path) -> list[Any]:
    data = json.loads(path.read_text(encoding="utf-8"))
    if isinstance(data, list):
        return data
    if isinstance(data, dict):
        for key in ("unique_findings", "findings", "items"):
            if isinstance(data.get(key), list):
                return list(data[key])
    return []


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Whole-app route crawler + 10-domain taxonomy audit + Chapman capture-recapture.",
    )
    parser.add_argument("--origin", default="http://127.0.0.1:8787", help="Running zpkt pages origin URL")
    parser.add_argument("--out-dir", type=Path, required=True, help="Directory for crawl_report.{json,md}")
    parser.add_argument("--cdp-port", type=int, default=9222, help="Chromium remote debugging port")
    parser.add_argument("--http-only", action="store_true", help="Only classify routes via HTTP (skip CDP browser)")
    parser.add_argument(
        "--engine-a", type=Path, default=None, help="Optional Engine A findings JSON for capture-recapture"
    )
    parser.add_argument(
        "--engine-b", type=Path, default=None, help="Optional Engine B findings JSON for capture-recapture"
    )
    args = parser.parse_args(argv)

    fa = _load_findings_from_json(args.engine_a) if args.engine_a else None
    fb = _load_findings_from_json(args.engine_b) if args.engine_b else None
    report = run_whole_app_crawl(
        origin=args.origin,
        out_dir=args.out_dir,
        cdp_port=args.cdp_port,
        http_only=args.http_only,
        findings_a=fa,
        findings_b=fb,
    )
    s = report["summary"]
    print(
        f"[whole_app_crawl] reachable={s['reachable_html_routes']} intentional_404={s['intentional_404_routes']} "
        f"broken={s['broken_routes']} cells={s['cells_passed']}/{s['cells_audited']} findings={s['unique_finding_count']}"
    )
    return 0 if s["broken_routes"] == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())

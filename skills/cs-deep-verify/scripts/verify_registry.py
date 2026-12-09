#!/usr/bin/env python3
"""Deterministic academic citation (arXiv / DOI) & package registry (PyPI / npm) verifier (v0.3.0).

Epistemic & Security Boundaries:
- `status: "found"` on PyPI/npm proves a package name is registered, NOT that it is
  trustworthy, actively maintained, or free from slopsquatting/typosquatting.
  Inspect `trust_signals` (release count, first upload date, source repository URL)
  before installing unfamiliar packages.
- `status: "not_found"` on Crossref DOI proves the DOI is absent from Crossref,
  NOT necessarily that the paper itself does not exist (e.g., OpenReview / arXiv-only
  works do not always register Crossref DOIs).

Usage:
  python verify_registry.py arxiv 1706.03762
  python verify_registry.py arxiv "Why Language Models Hallucinate"
  python verify_registry.py doi 10.1145/3442188.3445922
  python verify_registry.py pypi pydantic
  python verify_registry.py npm @cloudflare/workers-types
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from typing import Any
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET

USER_AGENT = "cs-truth-guard/0.3.0 (https://github.com/Yokiil/cs-truth-guard)"
ATOM_NS = {"a": "http://www.w3.org/2005/Atom"}
ARXIV_ID_RE = re.compile(
    r"^(?:arxiv:)?(?P<id>\d{4}\.\d{4,5}|[a-z\-]+(?:\.[a-z]{2})?/\d{7})(?:v\d+)?$",
    re.IGNORECASE,
)


def _http_get(url: str, timeout: float = 10.0) -> bytes:
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return resp.read()


def _clean_ws(text: str) -> str:
    return " ".join(text.split())


def _parse_arxiv_entries(xml_bytes: bytes) -> list[dict[str, Any]]:
    root = ET.fromstring(xml_bytes)
    entries: list[dict[str, Any]] = []
    for entry in root.findall("a:entry", ATOM_NS):
        entry_id = _clean_ws(entry.findtext("a:id", default="", namespaces=ATOM_NS))
        title = _clean_ws(entry.findtext("a:title", default="", namespaces=ATOM_NS))
        if not entry_id or (title.lower() == "error" and "api/errors" in entry_id):
            continue
        authors = [
            _clean_ws(author.findtext("a:name", default="", namespaces=ATOM_NS))
            for author in entry.findall("a:author", ATOM_NS)
            if author.findtext("a:name", default="", namespaces=ATOM_NS).strip()
        ]
        if not title or not authors:
            continue
        published = _clean_ws(entry.findtext("a:published", default="", namespaces=ATOM_NS))
        summary = _clean_ws(entry.findtext("a:summary", default="", namespaces=ATOM_NS))
        short_id = entry_id.rsplit("/abs/", 1)[-1] if "/abs/" in entry_id else entry_id
        entries.append(
            {
                "arxiv_id": short_id,
                "title": title,
                "authors": authors,
                "published": published[:10] if published else "",
                "abs_url": entry_id,
                "summary_preview": summary[:320] + ("..." if len(summary) > 320 else ""),
            }
        )
    return entries


def verify_arxiv(query: str, max_results: int = 3) -> dict[str, Any]:
    raw = query.strip()
    if raw.startswith("http://") or raw.startswith("https://"):
        if "/abs/" in raw:
            raw = raw.split("/abs/", 1)[1].rstrip("/")
        elif "/pdf/" in raw:
            raw = raw.split("/pdf/", 1)[1].rstrip("/").removesuffix(".pdf")
        else:
            raw = raw.rstrip("/").rsplit("/", 1)[-1].removesuffix(".pdf")

    m = ARXIV_ID_RE.match(raw)
    try:
        if m:
            clean_id = m.group("id")
            url = f"https://export.arxiv.org/api/query?id_list={urllib.parse.quote(clean_id)}"
            entries = _parse_arxiv_entries(_http_get(url))
            if not entries:
                return {
                    "registry": "arxiv",
                    "mode": "id_lookup",
                    "query": query,
                    "status": "not_found",
                    "warning": "No paper exists on arXiv with this identifier. Do NOT cite this arXiv ID.",
                }
            return {
                "registry": "arxiv",
                "mode": "id_lookup",
                "query": query,
                "status": "found",
                "paper": entries[0],
            }

        q_exact = urllib.parse.quote(f'ti:"{raw}"')
        url = f"https://export.arxiv.org/api/query?search_query={q_exact}&max_results={max_results}"
        entries = _parse_arxiv_entries(_http_get(url))
        if not entries:
            q_broad = urllib.parse.quote(f"all:{raw}")
            url_broad = f"https://export.arxiv.org/api/query?search_query={q_broad}&max_results={max_results}"
            entries = _parse_arxiv_entries(_http_get(url_broad))

        if not entries:
            return {
                "registry": "arxiv",
                "mode": "title_search",
                "query": query,
                "status": "not_found",
                "epistemic_note": "No matching preprint found on arXiv; check conference proceedings (OpenReview/ACM/IEEE) before concluding non-existence.",
            }
        return {
            "registry": "arxiv",
            "mode": "title_search",
            "query": query,
            "status": "found",
            "matches": entries,
        }
    except urllib.error.HTTPError as exc:
        return {"registry": "arxiv", "query": query, "status": "http_error", "code": exc.code}
    except Exception as exc:
        return {"registry": "arxiv", "query": query, "status": "network_error", "error": str(exc)}


def verify_doi(doi_input: str) -> dict[str, Any]:
    clean = doi_input.strip()
    for prefix in ("https://doi.org/", "http://doi.org/", "doi:", "DOI:"):
        if clean.startswith(prefix):
            clean = clean[len(prefix) :].strip()
    url = f"https://api.crossref.org/works/{urllib.parse.quote(clean, safe='/')}"
    try:
        payload = json.loads(_http_get(url))
        msg = payload.get("message", {})
        titles = msg.get("title") or []
        authors = []
        for a in msg.get("author") or []:
            full = " ".join(x for x in (a.get("given"), a.get("family")) if x)
            if full:
                authors.append(full)
        issued = (msg.get("issued") or {}).get("date-parts") or [[]]
        year = issued[0][0] if issued and issued[0] else None
        venues = msg.get("container-title") or []
        return {
            "registry": "crossref_doi",
            "query": doi_input,
            "status": "found",
            "work": {
                "doi": msg.get("DOI", clean),
                "title": titles[0] if titles else "",
                "authors": authors,
                "year": year,
                "venue": venues[0] if venues else "",
                "url": msg.get("URL", f"https://doi.org/{clean}"),
            },
        }
    except urllib.error.HTTPError as exc:
        if exc.code == 404:
            return {
                "registry": "crossref_doi",
                "query": doi_input,
                "status": "not_found",
                "warning": (
                    "DOI not found in Crossref (HTTP 404). Do not cite this DOI string directly. "
                    "Note: some ML conference papers (e.g., OpenReview) or DataCite records do not "
                    "use Crossref—verify via arXiv/OpenReview/publisher or mark unverified."
                ),
            }
        return {"registry": "crossref_doi", "query": doi_input, "status": "http_error", "code": exc.code}
    except Exception as exc:
        return {"registry": "crossref_doi", "query": doi_input, "status": "network_error", "error": str(exc)}


def _extract_pypi_trust_signals(info: dict[str, Any], releases_map: dict[str, Any]) -> dict[str, Any]:
    upload_dates: list[str] = []
    for files in releases_map.values():
        if isinstance(files, list):
            for f in files:
                if isinstance(f, dict):
                    ts = f.get("upload_time_iso_8601") or f.get("upload_time")
                    if isinstance(ts, str) and len(ts) >= 10:
                        upload_dates.append(ts[:10])
    upload_dates.sort()

    project_urls = info.get("project_urls") or {}
    all_urls = " ".join(str(v) for v in project_urls.values()) + " " + str(info.get("home_page") or "")
    has_repo_url = any(host in all_urls.lower() for host in ("github.com/", "gitlab.com/", "bitbucket.org/"))
    release_count = len(releases_map)

    signals: dict[str, Any] = {
        "total_published_releases": release_count,
        "first_release_date": upload_dates[0] if upload_dates else None,
        "latest_release_date": upload_dates[-1] if upload_dates else None,
        "has_public_repo_url": has_repo_url,
    }
    if release_count <= 1 or not has_repo_url:
        signals["caution"] = (
            "Low release history or missing source repository link—verify publisher identity "
            "and repository authenticity against slopsquatting/typosquatting before installing."
        )
    return signals


def verify_pypi(package_name: str) -> dict[str, Any]:
    clean = package_name.strip()
    url = f"https://pypi.org/pypi/{urllib.parse.quote(clean)}/json"
    try:
        payload = json.loads(_http_get(url))
        info = payload.get("info", {})
        releases_map = payload.get("releases") or {}
        trust_signals = _extract_pypi_trust_signals(info, releases_map)
        return {
            "registry": "pypi",
            "query": package_name,
            "status": "found",
            "epistemic_note": "Registry existence confirms package name registration, NOT security or task suitability.",
            "package": {
                "name": info.get("name", clean),
                "latest_version": info.get("version"),
                "requires_python": info.get("requires_python"),
                "summary": info.get("summary"),
                "project_urls": info.get("project_urls") or {},
            },
            "trust_signals": trust_signals,
        }
    except urllib.error.HTTPError as exc:
        if exc.code == 404:
            return {
                "registry": "pypi",
                "query": package_name,
                "status": "not_found",
                "warning": "Package does NOT exist on PyPI (hallucinated name / slopsquatting risk).",
            }
        return {"registry": "pypi", "query": package_name, "status": "http_error", "code": exc.code}
    except Exception as exc:
        return {"registry": "pypi", "query": package_name, "status": "network_error", "error": str(exc)}


def verify_npm(package_name: str) -> dict[str, Any]:
    clean = package_name.strip()
    encoded = urllib.parse.quote(clean, safe="@/")
    url = f"https://registry.npmjs.org/{encoded}/latest"
    try:
        payload = json.loads(_http_get(url))
        repo_info = payload.get("repository")
        repo_url = repo_info.get("url") if isinstance(repo_info, dict) else str(repo_info or "")
        has_repo = any(h in repo_url.lower() for h in ("github.com", "gitlab.com", "bitbucket.org"))
        trust_signals: dict[str, Any] = {"has_public_repo_url": has_repo}
        if not has_repo:
            trust_signals["caution"] = (
                "No public source repository linked in npm manifest—verify publisher identity "
                "against slopsquatting/typosquatting before installing."
            )
        return {
            "registry": "npm",
            "query": package_name,
            "status": "found",
            "epistemic_note": "Registry existence confirms package name registration, NOT security or task suitability.",
            "package": {
                "name": payload.get("name", clean),
                "latest_version": payload.get("version"),
                "description": payload.get("description"),
                "homepage": payload.get("homepage"),
                "license": payload.get("license"),
            },
            "trust_signals": trust_signals,
        }
    except urllib.error.HTTPError as exc:
        if exc.code == 404:
            return {
                "registry": "npm",
                "query": package_name,
                "status": "not_found",
                "warning": "Package does NOT exist on npm (hallucinated name / slopsquatting risk).",
            }
        return {"registry": "npm", "query": package_name, "status": "http_error", "code": exc.code}
    except Exception as exc:
        return {"registry": "npm", "query": package_name, "status": "network_error", "error": str(exc)}


def main(argv: list[str] | None = None) -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")

    parser = argparse.ArgumentParser(
        description="Verify academic papers (arXiv/DOI) and packages (PyPI/npm) with trust signals."
    )
    parser.add_argument(
        "registry",
        choices=["arxiv", "doi", "pypi", "npm"],
        help="Target authoritative registry to query.",
    )
    parser.add_argument("queries", nargs="+", help="One or more IDs, titles, or package names to verify.")
    args = parser.parse_args(argv)

    dispatch = {
        "arxiv": verify_arxiv,
        "doi": verify_doi,
        "pypi": verify_pypi,
        "npm": verify_npm,
    }[args.registry]

    results = [dispatch(q) for q in args.queries]
    print(json.dumps({"results": results}, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

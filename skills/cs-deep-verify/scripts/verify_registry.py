#!/usr/bin/env python3
"""Deterministic registry, repository, link & academic verifier for cs-truth-guard (v0.10.0).

Supported registries (all zero-dependency, no API key required):
- `arxiv`: Verify arXiv IDs (modern & legacy `cs/...`) or search exact paper titles.
- `openalex`: Verify general CS/engineering conference & journal papers (OSDI, USENIX, ICSE, NeurIPS, IEEE, ACM) not on arXiv.
- `doi`: Verify Crossref DOIs.
- `pypi`: Verify Python package registration + supply-chain trust signals (release count, dates, repo link).
- `npm`: Verify npm package registration + source repo link signal.
- `github`: Verify GitHub `<owner>/<repo>` existence, `archived` (abandoned) status, and last push staleness (>2 years).
- `url`: Verify public `http(s)://` documentation URLs against 404/dead links (with SSRF private-IP protection).

Usage:
  python verify_registry.py arxiv 2509.04664 "Why Language Models Hallucinate"
  python verify_registry.py openalex "We Have a Package for You! A Comprehensive Analysis of Package Hallucinations"
  python verify_registry.py github obra/superpowers https://github.com/Yokiil/cs-truth-guard
  python verify_registry.py url https://docs.pydantic.dev/latest/
  python verify_registry.py pypi pydantic
  python verify_registry.py npm @cloudflare/workers-types
"""

from __future__ import annotations

import argparse
from datetime import datetime, timezone
import email.message
import ipaddress
import importlib.util
import json
import os
from pathlib import Path
import re
import shutil
import socket
import ssl
import subprocess
import sys
from typing import Any
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET

try:
    import certifi  # Optional Mozilla CA bundle fallback for portable Pythons
except ImportError:  # pragma: no cover
    certifi = None  # type: ignore[assignment]


# Standalone CLI and file-based host loaders need the same bundled contract.
_contract_spec = importlib.util.spec_from_file_location("truth_contract", Path(__file__).with_name("truth_contract.py"))
assert _contract_spec is not None and _contract_spec.loader is not None
contract = importlib.util.module_from_spec(_contract_spec)
_contract_spec.loader.exec_module(contract)

registry_result = contract.by_status(passed={"found", "alive"}, failed={"not_found", "dead_link", "invalid_format"})

USER_AGENT = "cs-truth-guard/0.10.0 (https://github.com/Yokiil/cs-truth-guard)"
ATOM_NS = {"a": "http://www.w3.org/2005/Atom"}
ARXIV_ID_RE = re.compile(
    r"^(?:arxiv:)?(?P<id>\d{4}\.\d{4,5}|[a-z\-]+(?:\.[a-z]{2})?/\d{7})(?:v\d+)?$",
    re.IGNORECASE,
)
GITHUB_REPO_RE = re.compile(
    r"^(?:https?://github\.com/)?(?P<owner>[A-Za-z0-9_.\-]+)/(?P<repo>[A-Za-z0-9_.\-]+?)(?:\.git)?/?$"
)


CURL_META_MARKER = b"\n__CS_TRUTH_GUARD_CURL_META__:"


def _is_ssl_verification_error(exc: BaseException) -> bool:
    if isinstance(exc, ssl.SSLError):
        return True
    if isinstance(exc, urllib.error.URLError) and isinstance(getattr(exc, "reason", None), ssl.SSLError):
        return True
    msg = str(exc).upper()
    return "CERTIFICATE_VERIFY_FAILED" in msg or "SSL: CERTIFICATE" in msg


def _build_certifi_ssl_context() -> ssl.SSLContext | None:
    if certifi is None:
        return None
    cafile = certifi.where()
    if not cafile or not os.path.isfile(cafile):
        return None
    return ssl.create_default_context(cafile=cafile)


def _curl_request(
    url: str,
    *,
    timeout: float = 10.0,
    headers: dict[str, str] | None = None,
    max_redirects: int = 5,
) -> tuple[int, str, bytes]:
    """OS-trust-store TLS fallback using native `curl` (Windows Schannel / macOS SecureTransport / Linux CA).

    Security invariants:
    - NEVER disables TLS certificate or hostname verification (`-k` / `--insecure` is strictly forbidden).
    - Restricts protocols to `http,https` and validates EVERY redirect hop through `_assert_public_http_url`
      so SSRF protection is identical to `_SafePublicRedirectHandler`.
    """
    curl_bin = shutil.which("curl.exe" if os.name == "nt" else "curl") or shutil.which("curl")
    if not curl_bin:
        raise RuntimeError("Native `curl` binary is unavailable for OS-trust-store TLS fallback.")

    curr_url = url
    max_time = str(max(2, int(round(timeout))))
    for _ in range(max_redirects + 1):
        _assert_public_http_url(curr_url)
        cmd = [
            curl_bin,
            "-sS",
            "--proto",
            "=http,https",
            "--max-time",
            max_time,
            "-w",
            "\n__CS_TRUTH_GUARD_CURL_META__:%{http_code}\t%{redirect_url}",
        ]
        for hk, hv in (headers or {}).items():
            cmd.extend(["-H", f"{hk}: {hv}"])
        cmd.append(curr_url)

        proc = subprocess.run(
            cmd,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            timeout=timeout + 3.0,
            check=False,
        )
        raw_out = proc.stdout or b""
        marker_idx = raw_out.rfind(CURL_META_MARKER)
        if proc.returncode != 0 and marker_idx < 0:
            err_txt = (proc.stderr or b"").decode("utf-8", errors="ignore").strip()
            raise urllib.error.URLError(err_txt or f"curl exited with code {proc.returncode}")

        body = raw_out[:marker_idx] if marker_idx >= 0 else raw_out
        meta_raw = raw_out[marker_idx + len(CURL_META_MARKER) :].decode("utf-8", errors="ignore").strip() if marker_idx >= 0 else "0\t"
        parts = meta_raw.split("\t", 1)
        code = int(parts[0]) if parts and parts[0].isdigit() else 0
        redirect_url = parts[1].strip() if len(parts) > 1 else ""

        if code in (301, 302, 303, 307, 308) and redirect_url:
            curr_url = urllib.parse.urljoin(curr_url, redirect_url)
            continue
        if code >= 400:
            raise urllib.error.HTTPError(curr_url, code, f"HTTP {code}", email.message.Message(), None)
        if code == 0:
            err_txt = (proc.stderr or b"").decode("utf-8", errors="ignore").strip()
            raise urllib.error.URLError(err_txt or "curl returned HTTP status 000")
        return (code, curr_url, body)

    raise urllib.error.HTTPError(curr_url, 310, "Too many redirects", email.message.Message(), None)


def _http_get(url: str, timeout: float = 10.0, extra_headers: dict[str, str] | None = None) -> bytes:
    headers = {"User-Agent": USER_AGENT}
    if extra_headers:
        headers.update(extra_headers)
    req = urllib.request.Request(url, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return resp.read()
    except Exception as exc:
        if not _is_ssl_verification_error(exc):
            raise
        certifi_ctx = _build_certifi_ssl_context()
        if certifi_ctx is not None:
            try:
                with urllib.request.urlopen(req, timeout=timeout, context=certifi_ctx) as resp:
                    return resp.read()
            except Exception as cert_exc:
                if not _is_ssl_verification_error(cert_exc):
                    raise
        _, _, body = _curl_request(url, timeout=timeout, headers=headers)
        return body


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


@registry_result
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
                    "tool": "verify_registry",
                    "registry": "arxiv",
                    "mode": "id_lookup",
                    "query": query,
                    "status": "not_found",
                    "warning": "No paper exists on arXiv with this identifier. Do NOT cite this arXiv ID.",
                }
            return {
                "tool": "verify_registry",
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
                "tool": "verify_registry",
                "registry": "arxiv",
                "mode": "title_search",
                "query": query,
                "status": "not_found",
                "epistemic_note": "No matching preprint found on arXiv; try `verify_registry.py openalex \"<title>\"` for conference/journal papers.",
            }
        return {
            "tool": "verify_registry",
            "registry": "arxiv",
            "mode": "title_search",
            "query": query,
            "status": "found",
            "matches": entries,
        }
    except urllib.error.HTTPError as exc:
        return {"tool": "verify_registry", "registry": "arxiv", "query": query, "status": "http_error", "code": exc.code}
    except Exception as exc:
        return {"tool": "verify_registry", "registry": "arxiv", "query": query, "status": "network_error", "error": str(exc)}


@registry_result
def verify_openalex(query: str, max_results: int = 3) -> dict[str, Any]:
    """Search OpenAlex across 250M+ CS conference & journal papers (covers non-arXiv venues)."""
    clean = query.strip()
    url = f"https://api.openalex.org/works?search={urllib.parse.quote(clean)}&per-page={max_results}"
    try:
        payload = json.loads(_http_get(url))
        raw_results = payload.get("results") or []
        if not raw_results:
            return {
                "tool": "verify_registry",
                "registry": "openalex",
                "query": query,
                "status": "not_found",
            }

        matches: list[dict[str, Any]] = []
        for item in raw_results[:max_results]:
            loc = (item.get("primary_location") or {}).get("source") or {}
            authors = [
                a.get("author", {}).get("display_name")
                for a in (item.get("authorships") or [])
                if isinstance(a, dict) and (a.get("author") or {}).get("display_name")
            ]
            oa = item.get("open_access") or {}
            matches.append(
                {
                    "title": item.get("title") or item.get("display_name") or "",
                    "year": item.get("publication_year"),
                    "authors": authors[:10],
                    "venue": loc.get("display_name") or "",
                    "doi": item.get("doi") or "",
                    "oa_url": oa.get("oa_url") or "",
                    "cited_by_count": item.get("cited_by_count", 0),
                }
            )
        return {
            "tool": "verify_registry",
            "registry": "openalex",
            "query": query,
            "status": "found",
            "matches": matches,
        }
    except urllib.error.HTTPError as exc:
        return {"tool": "verify_registry", "registry": "openalex", "query": query, "status": "http_error", "code": exc.code}
    except Exception as exc:
        return {"tool": "verify_registry", "registry": "openalex", "query": query, "status": "network_error", "error": str(exc)}


@registry_result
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
            "tool": "verify_registry",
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
                "tool": "verify_registry",
                "registry": "crossref_doi",
                "query": doi_input,
                "status": "not_found",
                "warning": (
                    "DOI not found in Crossref (HTTP 404). Do not cite this DOI string directly. "
                    "Note: some ML conference papers (e.g., OpenReview) or DataCite records do not "
                    "use Crossref—verify via `openalex` / `arxiv` or mark unverified."
                ),
            }
        return {"tool": "verify_registry", "registry": "crossref_doi", "query": doi_input, "status": "http_error", "code": exc.code}
    except Exception as exc:
        return {"tool": "verify_registry", "registry": "crossref_doi", "query": doi_input, "status": "network_error", "error": str(exc)}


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


@registry_result
def verify_pypi(package_name: str) -> dict[str, Any]:
    clean = package_name.strip()
    url = f"https://pypi.org/pypi/{urllib.parse.quote(clean)}/json"
    try:
        payload = json.loads(_http_get(url))
        info = payload.get("info", {})
        releases_map = payload.get("releases") or {}
        trust_signals = _extract_pypi_trust_signals(info, releases_map)
        return {
            "tool": "verify_registry",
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
                "tool": "verify_registry",
                "registry": "pypi",
                "query": package_name,
                "status": "not_found",
                "warning": "Package does NOT exist on PyPI (hallucinated name / slopsquatting risk).",
            }
        return {"tool": "verify_registry", "registry": "pypi", "query": package_name, "status": "http_error", "code": exc.code}
    except Exception as exc:
        return {"tool": "verify_registry", "registry": "pypi", "query": package_name, "status": "network_error", "error": str(exc)}


@registry_result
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
            "tool": "verify_registry",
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
                "tool": "verify_registry",
                "registry": "npm",
                "query": package_name,
                "status": "not_found",
                "warning": "Package does NOT exist on npm (hallucinated name / slopsquatting risk).",
            }
        return {"tool": "verify_registry", "registry": "npm", "query": package_name, "status": "http_error", "code": exc.code}
    except Exception as exc:
        return {"tool": "verify_registry", "registry": "npm", "query": package_name, "status": "network_error", "error": str(exc)}


def _gh_api_fetch_repo(owner: str, repo: str, api_url: str, timeout: float = 10.0) -> dict[str, Any] | None:
    """Authenticated `gh api repos/<owner>/<repo>` fallback for rate-limited (HTTP 403/429) or proxy environments."""
    gh_bin = shutil.which("gh")
    if not gh_bin:
        return None
    try:
        proc = subprocess.run(
            [gh_bin, "api", f"repos/{owner}/{repo}"],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=timeout,
            check=False,
        )
    except Exception:
        return None
    if proc.returncode == 0 and proc.stdout.strip():
        try:
            parsed = json.loads(proc.stdout)
            return parsed if isinstance(parsed, dict) else None
        except json.JSONDecodeError:
            return None
    combined_err = f"{proc.stderr or ''}\n{proc.stdout or ''}"
    if "404" in combined_err or "Not Found" in combined_err:
        raise urllib.error.HTTPError(api_url, 404, "Not Found", email.message.Message(), None)
    return None


def _format_github_repo_payload(repo_input: str, owner: str, repo: str, data: dict[str, Any]) -> dict[str, Any]:
    archived = bool(data.get("archived"))
    disabled = bool(data.get("disabled"))
    pushed_at = str(data.get("pushed_at") or "")
    pushed_date = pushed_at[:10] if len(pushed_at) >= 10 else None
    lic = (data.get("license") or {}).get("spdx_id") if isinstance(data.get("license"), dict) else None

    warnings: list[str] = []
    if archived:
        warnings.append(
            "ARCHIVED: This repository is archived (read-only / unmaintained). Warn the user before recommending it."
        )
    if disabled:
        warnings.append("DISABLED: This repository is marked disabled on GitHub.")
    if pushed_date:
        try:
            dt_push = datetime.fromisoformat(pushed_date).replace(tzinfo=timezone.utc)
            age_days = (datetime.now(timezone.utc) - dt_push).days
            if age_days > 730 and not archived:
                warnings.append(
                    f"STALE: No commits pushed in {age_days // 365}+ years (last push: {pushed_date}); verify compatibility with current runtimes."
                )
        except ValueError:
            pass

    return {
        "tool": "verify_registry",
        "registry": "github",
        "query": repo_input,
        "status": "found",
        "repository": {
            "full_name": data.get("full_name", f"{owner}/{repo}"),
            "html_url": data.get("html_url", f"https://github.com/{owner}/{repo}"),
            "description": data.get("description") or "",
            "archived": archived,
            "disabled": disabled,
            "stargazers_count": data.get("stargazers_count", 0),
            "default_branch": data.get("default_branch", "main"),
            "pushed_at": pushed_date,
            "license": lic,
        },
        "maintenance_warnings": warnings,
    }


@registry_result
def verify_github(repo_input: str) -> dict[str, Any]:
    """Verify GitHub repository existence, archived/disabled status, and maintenance freshness."""
    m = GITHUB_REPO_RE.match(repo_input.strip())
    if not m:
        return {
            "tool": "verify_registry",
            "registry": "github",
            "query": repo_input,
            "status": "invalid_format",
            "error": "Expected '<owner>/<repo>' or 'https://github.com/<owner>/<repo>'.",
        }

    owner, repo = m.group("owner"), m.group("repo")
    api_url = f"https://api.github.com/repos/{urllib.parse.quote(owner)}/{urllib.parse.quote(repo)}"
    headers: dict[str, str] = {"Accept": "application/vnd.github+json"}
    gh_token = os.environ.get("GITHUB_TOKEN") or os.environ.get("GH_TOKEN")
    if gh_token:
        headers["Authorization"] = f"Bearer {gh_token}"

    try:
        data = json.loads(_http_get(api_url, extra_headers=headers))
        return _format_github_repo_payload(repo_input, owner, repo, data)
    except urllib.error.HTTPError as exc:
        if exc.code in (403, 429):
            try:
                gh_data = _gh_api_fetch_repo(owner, repo, api_url)
            except urllib.error.HTTPError as gh_http_exc:
                exc = gh_http_exc
                gh_data = None
            if gh_data is not None:
                return _format_github_repo_payload(repo_input, owner, repo, gh_data)
        if exc.code == 404:
            return {
                "tool": "verify_registry",
                "registry": "github",
                "query": repo_input,
                "status": "not_found",
                "warning": "GitHub repository returned 404 (does not exist or is private). Do NOT cite this repository URL.",
            }
        return {"tool": "verify_registry", "registry": "github", "query": repo_input, "status": "http_error", "code": exc.code}
    except Exception as exc:
        try:
            gh_data = _gh_api_fetch_repo(owner, repo, api_url)
            if gh_data is not None:
                return _format_github_repo_payload(repo_input, owner, repo, gh_data)
        except urllib.error.HTTPError as gh_http_exc:
            if gh_http_exc.code == 404:
                return {
                    "tool": "verify_registry",
                    "registry": "github",
                    "query": repo_input,
                    "status": "not_found",
                    "warning": "GitHub repository returned 404 (does not exist or is private). Do NOT cite this repository URL.",
                }
        return {"tool": "verify_registry", "registry": "github", "query": repo_input, "status": "network_error", "error": str(exc)}


FAKE_IP_TUN_NET = ipaddress.ip_network("198.18.0.0/15")


def _assert_public_http_url(target_url: str) -> None:
    """Reject non-http(s) schemes and private/loopback/link-local/metadata IP targets (SSRF guard).

    Allows RFC 2544 `198.18.0.0/15` ONLY when returned by DNS resolution for a non-IP external
    domain name so developer machines running Clash/Sing-box TUN Fake-IP DNS work seamlessly,
    while still blocking direct `http://198.18.x.x` IP literals and all RFC1918/loopback/metadata IPs.
    """
    parsed = urllib.parse.urlparse(target_url)
    if parsed.scheme.lower() not in ("http", "https"):
        raise ValueError(f"Unsupported URL scheme '{parsed.scheme}'; only public http/https URLs are allowed.")
    host = parsed.hostname
    if not host:
        raise ValueError("Missing hostname in URL.")
    host_l = host.lower()
    if host_l in ("localhost", "localhost.localdomain") or host_l.endswith((".local", ".internal", ".lan")):
        raise ValueError(f"Refusing to probe local/internal hostname '{host}'.")

    is_ip_literal = False
    try:
        ipaddress.ip_address(host)
        is_ip_literal = True
    except ValueError:
        is_ip_literal = False

    infos = socket.getaddrinfo(host, parsed.port or (443 if parsed.scheme.lower() == "https" else 80))
    if not infos:
        raise ValueError(f"Could not resolve hostname: {host}")

    for info in infos:
        ip_str = info[4][0]
        ip_obj = ipaddress.ip_address(ip_str)
        # Allow Fake-IP TUN DNS range (198.18.0.0/15) ONLY for external domain names, never IP literals
        if not is_ip_literal and "." in host_l and ip_obj in FAKE_IP_TUN_NET:
            continue
        if (
            ip_obj.is_private
            or ip_obj.is_loopback
            or ip_obj.is_link_local
            or ip_obj.is_multicast
            or ip_obj.is_reserved
            or ip_obj.is_unspecified
        ):
            raise ValueError(f"Refusing to probe non-public IP address ({ip_str}) for host '{host}'.")


class _SafePublicRedirectHandler(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        _assert_public_http_url(newurl)
        return super().redirect_request(req, fp, code, msg, headers, newurl)


@registry_result
def verify_url(url_input: str, timeout: float = 10.0) -> dict[str, Any]:
    """Check whether a public documentation/reference URL is alive or a 404 dead link."""
    clean = url_input.strip()
    try:
        _assert_public_http_url(clean)
    except ValueError as exc:
        return {"tool": "verify_registry", "registry": "url", "query": url_input, "status": "blocked_or_invalid", "error": str(exc)}

    opener = urllib.request.build_opener(_SafePublicRedirectHandler)
    for method in ("HEAD", "GET"):
        headers = {"User-Agent": USER_AGENT}
        if method == "GET":
            headers["Range"] = "bytes=0-2047"
        req = urllib.request.Request(clean, headers=headers, method=method)
        try:
            with opener.open(req, timeout=timeout) as resp:
                code = getattr(resp, "status", 200)
                final_url = resp.geturl()
                _ = resp.read(512) if method == "GET" else b""
                return {
                    "tool": "verify_registry",
                    "registry": "url",
                    "query": url_input,
                    "status": "alive" if 200 <= code < 400 else "unexpected_status",
                    "http_status": code,
                    "final_url": final_url,
                }
        except urllib.error.HTTPError as exc:
            if method == "HEAD" and exc.code in (403, 405, 501):
                continue
            if exc.code in (404, 410):
                return {
                    "tool": "verify_registry",
                    "registry": "url",
                    "query": url_input,
                    "status": "dead_link",
                    "http_status": exc.code,
                    "warning": f"URL returned HTTP {exc.code} (dead/hallucinated link). Do NOT cite this URL.",
                }
            return {
                "tool": "verify_registry",
                "registry": "url",
                "query": url_input,
                "status": "http_error",
                "http_status": exc.code,
            }
        except ValueError as exc:
            return {"tool": "verify_registry", "registry": "url", "query": url_input, "status": "blocked_redirect", "error": str(exc)}
        except Exception as exc:
            if _is_ssl_verification_error(exc):
                certifi_ctx = _build_certifi_ssl_context()
                if certifi_ctx is not None:
                    try:
                        cert_opener = urllib.request.build_opener(
                            _SafePublicRedirectHandler,
                            urllib.request.HTTPSHandler(context=certifi_ctx),
                        )
                        with cert_opener.open(req, timeout=timeout) as resp:
                            code = getattr(resp, "status", 200)
                            final_url = resp.geturl()
                            _ = resp.read(512) if method == "GET" else b""
                            return {
                                "tool": "verify_registry",
                                "registry": "url",
                                "query": url_input,
                                "status": "alive" if 200 <= code < 400 else "unexpected_status",
                                "http_status": code,
                                "final_url": final_url,
                            }
                    except urllib.error.HTTPError as cert_http_exc:
                        if cert_http_exc.code in (404, 410):
                            return {
                                "tool": "verify_registry",
                                "registry": "url",
                                "query": url_input,
                                "status": "dead_link",
                                "http_status": cert_http_exc.code,
                                "warning": f"URL returned HTTP {cert_http_exc.code} (dead/hallucinated link). Do NOT cite this URL.",
                            }
                    except ValueError as redir_exc:
                        return {"tool": "verify_registry", "registry": "url", "query": url_input, "status": "blocked_redirect", "error": str(redir_exc)}
                    except Exception:
                        pass
                try:
                    code, final_url, _ = _curl_request(
                        clean,
                        timeout=timeout,
                        headers={"User-Agent": USER_AGENT, "Range": "bytes=0-2047"},
                    )
                    return {
                        "tool": "verify_registry",
                        "registry": "url",
                        "query": url_input,
                        "status": "alive" if 200 <= code < 400 else "unexpected_status",
                        "http_status": code,
                        "final_url": final_url,
                    }
                except urllib.error.HTTPError as curl_http_exc:
                    if curl_http_exc.code in (404, 410):
                        return {
                            "tool": "verify_registry",
                            "registry": "url",
                            "query": url_input,
                            "status": "dead_link",
                            "http_status": curl_http_exc.code,
                            "warning": f"URL returned HTTP {curl_http_exc.code} (dead/hallucinated link). Do NOT cite this URL.",
                        }
                    return {
                        "tool": "verify_registry",
                        "registry": "url",
                        "query": url_input,
                        "status": "http_error",
                        "http_status": curl_http_exc.code,
                    }
                except ValueError as curl_redir_exc:
                    return {"tool": "verify_registry", "registry": "url", "query": url_input, "status": "blocked_redirect", "error": str(curl_redir_exc)}
                except Exception as curl_exc:
                    return {"tool": "verify_registry", "registry": "url", "query": url_input, "status": "unreachable", "error": str(curl_exc)}
            return {"tool": "verify_registry", "registry": "url", "query": url_input, "status": "unreachable", "error": str(exc)}

    return {"tool": "verify_registry", "registry": "url", "query": url_input, "status": "unreachable"}


def main(argv: list[str] | None = None) -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")

    parser = argparse.ArgumentParser(
        description="Verify papers (arXiv/OpenAlex/DOI), packages (PyPI/npm), GitHub repos, and public URLs."
    )
    parser.add_argument(
        "registry",
        choices=["arxiv", "openalex", "doi", "pypi", "npm", "github", "url"],
        help="Target authoritative registry or verifier.",
    )
    parser.add_argument("queries", nargs="+", help="One or more IDs, titles, package names, repos, or URLs.")
    args = parser.parse_args(argv)

    dispatch = {
        "arxiv": verify_arxiv,
        "openalex": verify_openalex,
        "doi": verify_doi,
        "pypi": verify_pypi,
        "npm": verify_npm,
        "github": verify_github,
        "url": verify_url,
    }[args.registry]

    results = [{"tool": "verify_registry", **dispatch(q)} for q in args.queries]
    report = {"tool": "verify_registry", "results": results, **contract.aggregate(r["verdict"] for r in results)}
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return contract.exit_code(report)


if __name__ == "__main__":
    raise SystemExit(main())

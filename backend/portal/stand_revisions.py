"""Bounded, read-only observations; never alter frozen execution snapshots or fetch refs."""
from datetime import UTC, datetime
from functools import lru_cache
from pathlib import Path
import re
from threading import RLock
from time import monotonic
from urllib.parse import urlsplit

from . import stand_catalog as catalog
from .stand_contract import SHA
from .stand_git import GitSourceError, parse_git_url
from .git_provider import GitProviderError, repository_on_server

TTL_SECONDS = 30
_lock = RLock()


def commit_url(git_url: str, provider: str, sha: str, *, allow_short: bool = False) -> str | None:
    """Build a safe commit URL; short legacy prefixes require explicit opt-in."""
    valid_sha = isinstance(sha, str) and (SHA.fullmatch(sha) or (
        allow_short and re.fullmatch(r"[0-9a-fA-F]{7,64}", sha)))
    if provider not in ("github", "gitlab") or not valid_sha:
        return None
    try:
        canonical, _, _ = parse_git_url(git_url)
        segments = urlsplit(canonical).path.strip("/").split("/")
        if len(segments) < 2 or (provider == "github" and len(segments) != 2):
            return None
        base = canonical[:-4] if canonical.lower().endswith(".git") else canonical
        return base + ("/commit/" if provider == "github" else "/-/commit/") + sha.lower()
    except GitSourceError:
        return None


def repository_sources(session, projects):
    """Read only URL/provider fields once per projection, never token storage."""
    from sqlalchemy import select
    from .models import GitServer, StandRepository
    return {(project, key): (url, provider, base_url) for project, key, url, provider, base_url in session.execute(
        select(StandRepository.project, StandRepository.key, StandRepository.git_url,
               GitServer.provider, GitServer.base_url)
        .outerjoin(GitServer, StandRepository.git_server_id == GitServer.id)
        .where(StandRepository.project.in_(list(projects))))}


@lru_cache(maxsize=256)
def _origin(path: Path, tick: int):
    try:
        values = catalog._git(path, "config", "--get-all", "remote.origin.url").splitlines()
        return values[0] if len(values) == 1 else ""
    except catalog.CatalogError:
        return None


def _source_link(sha, configured, origin):
    url, provider, server = configured or (None, None, None)
    if provider in ("gitlab", "github") and server:
        try:
            selected = repository_on_server(server, origin if origin is not None else url)
        except GitProviderError:
            return None
        return commit_url(selected, provider, sha)
    # Only exact public origins have a built-in provider identity. An unknown
    # internal server or "other" provider never inherits a guessed URL layout.
    if configured and provider is not None:
        return None
    candidate = origin if origin is not None else url
    try:
        canonical, _, _ = parse_git_url(candidate)
        public_provider = {"github.com": "github", "gitlab.com": "gitlab"}.get(urlsplit(canonical).netloc)
        return commit_url(canonical, public_provider, sha)
    except GitSourceError:
        return None


@lru_cache(maxsize=256)
def _repository(raw_path: str, source: str, tick: int):
    try:
        path = catalog.checked_clone(Path(raw_path))
        prefixes = catalog._ref_prefixes(catalog.Host("", "", 1, 1, {}, source))
        refs = {}
        for line in catalog._git(path, "for-each-ref", "--format=%(refname)%09%(objectname)%09%(symref)%09.", *prefixes).splitlines():
            name, sha, symbolic, _ = line.split("\t")
            if not symbolic:
                refs[name] = sha
        return path, prefixes, refs, datetime.now(UTC).isoformat()
    except (catalog.CatalogError, OSError, ValueError):
        return None


@lru_cache(maxsize=2048)
def _commit_date(path: Path, sha: str, tick: int):
    try:
        value = catalog._git(path, "show", "--no-patch", "--format=%cI", "--end-of-options", sha + "^{commit}")
        return datetime.fromisoformat(value).isoformat()
    except (catalog.CatalogError, ValueError):
        return None


@lru_cache(maxsize=2048)
def _ahead(path: Path, sha: str, tip: str, tick: int):
    if sha == tip:
        return False
    try:
        # Nonzero (including diverged/missing history) stays unknown, never "new".
        catalog._git(path, "merge-base", "--is-ancestor", sha, tip)
        return True
    except catalog.CatalogError:
        return None


def component_revisions(project: str, host_id: str | None, components: list[dict], *, current: bool = False,
                        sources=None) -> list[dict]:
    """Return public metadata parallel to components; source means observed local refs.

    Cache successes and unavailable observations for 30 seconds. The lock coalesces
    concurrent list/detail polling, and shared clones/SHAs reuse one observation.
    """
    try:
        host = catalog.load_hosts().get(host_id)
    except catalog.CatalogError:
        host = None
    tick = int(monotonic() // TTL_SECONDS)
    output = []
    with _lock:
        for component in components:
            item = {"commit_date": None, "commit_url": None, "has_new_commits": None,
                    "revision_source": None, "revision_checked_at": None}
            output.append(item)
            sha = component.get("sha")
            if not isinstance(sha, str) or not SHA.fullmatch(sha):
                continue
            configured = (sources or {}).get((project, component.get("repository")))
            item["commit_url"] = _source_link(sha, configured, None)
            if host is None:
                continue
            path = host.repositories.get(project, {}).get(component.get("repository"))
            if path is None or not path.is_absolute():
                continue
            observed = _repository(str(path), host.ref_source, tick)
            if observed is None:
                continue
            clone, (branches, tags), refs, checked_at = observed
            item["commit_url"] = _source_link(sha, configured, _origin(clone, tick))
            item.update(commit_date=_commit_date(clone, sha, tick), revision_source=host.ref_source,
                        revision_checked_at=checked_at)
            requested = component.get("requested_ref")
            if (not current or not isinstance(requested, str) or requested == "HEAD"
                    or re.fullmatch(r"[0-9a-fA-F]{4,64}", requested)):
                continue
            if requested.startswith("refs/heads/"):
                branch = branches + requested.removeprefix("refs/heads/")
            elif requested.startswith("refs/") or tags + requested in refs:
                continue
            else:
                branch = branches + requested
            tip = refs.get(branch)
            if tip is not None and SHA.fullmatch(tip):
                item["has_new_commits"] = _ahead(clone, sha.lower(), tip.lower(), tick)
    return output

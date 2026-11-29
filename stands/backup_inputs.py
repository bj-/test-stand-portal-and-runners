"""Resolve private restore inputs. Only metadata leaves the worker's configuration."""
from dataclasses import dataclass
import hashlib
from ipaddress import IPv4Address
from pathlib import Path
import re

from . import stand


SHA256 = re.compile(r"[0-9a-f]{64}")
INPUTS_CAPABILITY = "stand-template-v1-inputs"


def private_file(raw):
    path = Path(stand.string(raw, "backup input file"))
    if (not raw.isprintable() or not path.is_absolute() or ":" in path.as_posix()[len(path.drive):]
            or any(stand.is_link(p) for p in (path, *path.parents))):
        stand.fail("backup input: absolute regular path without aliases required")
    path = path.resolve()
    if any((p / ".git").exists() for p in path.parents):
        stand.fail("backup inputs must be outside Git checkouts")
    return path


@dataclass(frozen=True)
class Backup:
    source: str
    sha256: str
    archive: Path
    identity: Path

    def mounts(self, checkpoint):
        try:
            archive, identity = (private_file(str(path)) for path in (self.archive, self.identity))
            if not archive.is_file() or not identity.is_file() or archive == identity:
                stand.fail("backup input: local archive or identity is unavailable")
            digest = hashlib.sha256()
            with archive.open("rb") as stream:
                for block in iter(lambda: stream.read(1024 * 1024), b""):
                    checkpoint()
                    digest.update(block)
        except OSError:
            stand.fail("backup input: local archive or identity is unavailable")
        if digest.hexdigest() != self.sha256:
            stand.fail("backup input: encrypted archive SHA-256 no longer matches")
        return ["--volume", f"{archive.as_posix()}:/portal-backup/archive.age:ro",
                "--volume", f"{identity.as_posix()}:/portal-backup/identity.agekey:ro"]


def catalogue(entries, projects, roots, publish_ip):
    if not isinstance(entries, dict) or (entries and not IPv4Address(publish_ip).is_loopback):
        stand.fail("backup inputs require loopback-only publication")
    backups = {}
    for project, sources in entries.items():
        if project not in projects or not isinstance(sources, dict):
            stand.fail("backup input: unknown project or invalid catalogue")
        backups[project] = {}
        for source, metadata in sources.items():
            stand.identifier(source, "backup source ID")
            stand.obj(metadata, ("archive", "identity", "sha256"), label="backup input")
            digest = stand.string(metadata["sha256"], "backup SHA-256")
            if not SHA256.fullmatch(digest):
                stand.fail("backup input: expected lowercase SHA-256")
            archive, identity = (private_file(metadata[key]) for key in ("archive", "identity"))
            if archive == identity or any(stand.contains(root, p) for root in roots for p in (archive, identity)):
                stand.fail("backup inputs must be outside code and worker workspaces")
            backups[project][source] = Backup(source, digest, archive, identity)
    return backups


def resolve(config, project, parameters, digest):
    source = parameters.get("backup_source", "")
    if not source:
        if digest is not None:
            stand.fail("backup input: unexpected SHA-256")
        return None
    backup = config.get("backups", {}).get(project, {}).get(source)
    if backup is None or backup.sha256 != digest:
        stand.fail("backup input: source/digest not approved on this host")
    return backup

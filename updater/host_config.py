"""Trusted host settings shared by the Linux adapter and installer."""
import json
import os
from pathlib import Path
import re
from urllib.parse import urlsplit


def trusted(path, directory=False):
    """Reject links and paths writable by users other than root."""
    path = Path(path)
    if not path.is_absolute():
        raise ValueError('Host paths must be absolute')
    for item in (path, *path.parents):
        if item.is_symlink():
            raise ValueError('Host paths must not contain symbolic links')
        info = item.stat()
        if info.st_uid != 0 or info.st_mode & 0o022:
            raise ValueError('Host paths must be root-owned and not group/world writable')
    if directory and not path.is_dir():
        raise ValueError('Expected a host directory')


class HostConfig:
    PATHS = ('wrapper', 'work_dir', 'backups_dir', 'legacy_code', 'worker_path')

    def __init__(self, data):
        self.data = data
        self.profile = data['profile']
        if self.profile not in ('main', 'demo'):
            raise ValueError('Choose main or demo profile')
        for name in self.PATHS:
            value = data[name]
            if not isinstance(value, str) or not value or any(c in value for c in '\r\n\0'):
                raise ValueError('Invalid host path')
            path = Path(value)
            if not path.is_absolute() or '..' in path.parts:
                raise ValueError('Host paths must be absolute without parent traversal')
            setattr(self, name, path)
        self.agent_units = data.get('agent_units', [])
        if (not isinstance(self.agent_units, list)
                or any(not isinstance(x, str) or not re.fullmatch(r'[A-Za-z0-9_.@:-]+\.service', x)
                       for x in self.agent_units)):
            raise ValueError('Invalid agent service unit')
        self.site_config = None
        if data.get('site_config'):
            value = data['site_config']
            if not isinstance(value, str) or any(c in value for c in '\r\n\0'):
                raise ValueError('Invalid external site config')
            self.site_config = Path(value)
            if not self.site_config.is_absolute() or '..' in self.site_config.parts:
                raise ValueError('Site config must be an absolute path')
        for name in ('initial_image', 'runner_image', 'base_registry'):
            value = data[name]
            if not isinstance(value, str) or not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9._:/@-]*', value):
                raise ValueError('Invalid image or base registry')
            setattr(self, name, value)
        self.health_url = data['health_url']
        url = urlsplit(self.health_url)
        if (url.scheme not in ('http', 'https') or url.hostname not in ('127.0.0.1', '::1', 'localhost')
                or url.username or url.password or url.query or url.fragment
                or any(c in self.health_url for c in '\r\n\0')):
            raise ValueError('Health endpoint must be a secret-free loopback URL')
        self.validate_layout()

    def validate_layout(self, state_dir=None):
        # Never expose executable code, selection or journals through the queue.
        if state_dir is not None:
            state = Path(state_dir)
            for path in (self.work_dir, self.backups_dir, self.wrapper, self.worker_path, self.legacy_code):
                if path == state or state in path.parents or path in state.parents:
                    raise ValueError('Queue and trusted host paths must be separate')
        if (self.work_dir == self.backups_dir or self.work_dir in self.backups_dir.parents
                or self.backups_dir in self.work_dir.parents):
            raise ValueError('Backups must be outside work_dir')

    @classmethod
    def load(cls, path):
        trusted(path)
        config = cls(json.loads(path.read_text(encoding='utf-8')))
        trusted(config.wrapper)
        if not config.wrapper.is_file() or not os.access(config.wrapper, os.X_OK):
            raise ValueError('Host wrapper must be executable')
        for directory in (config.work_dir, config.backups_dir, config.work_dir / 'operations'):
            trusted(directory, directory=True)
        trusted(config.worker_path)
        trusted(config.legacy_code, directory=True)
        if config.site_config is not None:
            trusted(config.site_config)
        return config

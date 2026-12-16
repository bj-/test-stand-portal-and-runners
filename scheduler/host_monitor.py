"""Optional host inventory. Only a successful scheduler sync can start a sample."""
import logging
import os
import threading
import time

LOG = logging.getLogger("scheduler")


def docker_available():
    # Docker Desktop may be intentionally stopped at Windows logon.
    return os.name != "nt" or "dockerDesktopLinuxEngine" in os.listdir("\\\\.\\pipe\\")


class HostMonitor:
    def __init__(self, profile, origin):
        self.profile = profile
        self.origin = origin.rstrip("/")
        self.due = 0
        self.thread = None
        self.stop = threading.Event()
        self.cache = {}

    def cancel(self):
        # Do not reuse a pending scan or its cache across a disconnection.
        self.stop.set()
        self.cache = {}

    def on_sync(self):
        now = time.monotonic()
        if now < self.due or (self.thread and self.thread.is_alive()):
            return
        self.due = now + 60
        self.stop = threading.Event()
        self.thread = threading.Thread(target=self._sample, args=(self.stop, self.cache),
                                       daemon=True, name="scheduler-monitor")
        try:
            self.thread.start()
        except RuntimeError:
            LOG.warning("Host monitoring thread unavailable")

    def _sample(self, stop, cache):
        try:
            if stop.is_set() or not docker_available():
                cache.clear()
                return
            from stands import monitoring, stand, worker
            path = worker.private_path(self.profile, "monitor_profile")
            # Only inventory can reuse local Git root checks. Validate paths,
            # profile fields and credentials afresh for every sample.
            now = time.monotonic()
            if now >= cache.get("roots_expire", 0):
                cache.update(verified_roots=set(), roots_expire=now + 3600)
            config = worker.validate_config(stand.read_json(path), verified_roots=cache["verified_roots"])
            if config["portal_url"] != self.origin or config.get("monitoring"):
                LOG.warning("Host monitoring requires the same portal and a single collector")
                return
            if stop.is_set():
                return
            complete = monitoring.publish(config, worker.API(config), cache, stop)
            if not stop.is_set():
                if complete:
                    LOG.info("Host inventory delivered")
                else:
                    LOG.warning("Host inventory incomplete")
        except Exception:
            # Never log credentials, profile contents, command arguments or responses.
            LOG.warning("Host monitoring unavailable; diagnostic details suppressed")

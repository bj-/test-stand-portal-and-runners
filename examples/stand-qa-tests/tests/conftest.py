import json
import os
from urllib.request import HTTPRedirectHandler, ProxyHandler, build_opener

import pytest


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


@pytest.fixture
def get():
    # The stand server supplies the address of the deployed build. No production fallback.
    base = os.environ["AUTOTEST_BASE_URL"].rstrip("/")
    opener = build_opener(ProxyHandler({}), NoRedirect())

    def request(path, *, expect_json=True):
        with opener.open(base + path, timeout=15) as response:
            assert response.status == 200
            data = response.read(1024 * 1024)
            if expect_json:
                assert response.headers.get_content_type() == "application/json"
                return json.loads(data)
            return data

    return request

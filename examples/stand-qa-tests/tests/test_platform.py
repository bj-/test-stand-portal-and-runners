def test_api_health(get):
    document = get("/api/health")
    assert document.get("status") == "ok"


def test_web_ui(get):
    document = get("/", expect_json=False)
    assert b'<div id="root">' in document


def test_projects_api(get):
    projects = get("/api/projects")
    assert isinstance(projects, list) and any(item.get("code") for item in projects)

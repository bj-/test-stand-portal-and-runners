import re


def test_build_and_schema(get):
    document = get("/api/v1/version")
    assert re.fullmatch(r"[a-f0-9]{40,64}", document["commit"])
    assert document["version"]


def test_contract_version(get):
    document = get("/api/v1/contract-version")
    assert isinstance(document, dict) and document


def test_agent_guide(get):
    document = get("/api/v1/agent-guide")
    assert document["guide_version"]
    assert document["module_generation"]["workflow"]["entry"].startswith("/api/")

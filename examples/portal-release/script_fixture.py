"""Synthetic, offline package for permissions and browser acceptance."""
import json
import os
from pathlib import Path
from zipfile import ZipFile


TITLE = "Синтетический скрипт QA"
PREVIEW = """<!doctype html><meta charset="utf-8"><h1>Синтетический скрипт QA</h1>
<p>Только просмотр. Для выполнения нужны права.</p>
<details><summary>Шаг проверки</summary><p>Синтетический ожидаемый результат</p></details>
<button id="run-check" disabled>Выполнить проверку</button>
"""
LAUNCH = """<!doctype html><meta charset="utf-8"><h1>Синтетический скрипт QA</h1>
<button id="run-check" type="button">Выполнить проверку</button><p id="mode"></p>
<script>
window.addEventListener('message', event => {
  if (event.source === window.parent && event.data?.type === 'portal-script-response' && event.data?.id === 'qa-mode') {
    document.querySelector('#mode').textContent = event.data.data?.destructive ? 'Разрушающий режим' : 'Обычный режим';
  }
});
window.parent.postMessage({ type: 'portal-script-request', id: 'qa-mode', action: 'environment', data: {} }, '*');
document.querySelector('#run-check').addEventListener('click', () => {
  document.querySelector('#mode').textContent = 'Выполнена синтетическая проверка';
});
</script>
"""


def prepare_script(project: str):
    root = Path(os.environ.get("PORTAL_PROJECT_SCRIPTS", "/fixtures/project-scripts"))
    directory = root / "demo-script"
    directory.mkdir(parents=True, exist_ok=True)
    (directory / "manifest.json").write_text(json.dumps({"project": project, "title": TITLE,
        "targets": [], "frame_profiles": True}, ensure_ascii=False), encoding="utf-8")
    (directory / "index.html").write_text(LAUNCH, encoding="utf-8")
    (directory / "preview.html").write_text(PREVIEW, encoding="utf-8")
    with ZipFile(directory / "local.zip", "w") as archive:
        archive.writestr("index.html", "<!doctype html><title>standalone QA script</title>")

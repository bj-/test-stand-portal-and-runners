"""Локальная схема Test System и изолированные статические draw.io ресурсы."""
import base64
import binascii
import os
import tempfile
import zlib
from pathlib import Path
from urllib.parse import unquote
from xml.etree import ElementTree as ET

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import FileResponse, PlainTextResponse
from pydantic import BaseModel, Field

from . import config
from .auth import USER_ROLES, require, require_read

router = APIRouter(prefix="/api/test-system")
ASSETS = Path(__file__).with_name("test_system_assets")
MAX_XML_BYTES = 5 * 1024 * 1024
MAX_EXPANDED_BYTES = 20 * 1024 * 1024
READ = [Depends(require_read(*USER_ROLES))]
ADMIN = [Depends(require("admin"))]
CSP = (
    "default-src 'self'; script-src 'self' 'unsafe-inline'; "
    "style-src 'self' 'unsafe-inline'; img-src 'self' data: blob:; "
    "font-src 'self' data:; connect-src 'self'; frame-src 'self' blob:; "
    "worker-src 'self' blob:; object-src 'none'; base-uri 'self'; "
    "form-action 'self'; frame-ancestors 'self'"
)
VIEWER_FOLDERS = {"styles", "shapes", "stencils", "img", "images", "mxgraph", "math4", "fonts", "resources"}
STATIC_SUFFIXES = {
    ".html", ".js", ".css", ".xml", ".json", ".txt", ".properties", ".svg", ".png",
    ".jpg", ".jpeg", ".gif", ".webp", ".ico", ".woff", ".woff2", ".ttf", ".eot", ".otf", ".wasm",
}
INTERNAL_FOLDERS = {"web-inf", "meta-inf", "node_modules", "classes", "lib"}


class DiagramUpdate(BaseModel):
    xml: str = Field(min_length=1, max_length=MAX_XML_BYTES)


def _parse_xml(value: str) -> ET.Element:
    if "<!DOCTYPE" in value.upper() or "<!ENTITY" in value.upper():
        raise ValueError("DTD и entities запрещены")
    return ET.fromstring(value)


def _validate_xml(value: str) -> None:
    try:
        if len(value.encode("utf-8")) > MAX_XML_BYTES:
            raise HTTPException(413, "схема превышает 5 МиБ")
        document = _parse_xml(value)
        if document.tag != "mxfile" or not len(document) or any(page.tag != "diagram" for page in document):
            raise ValueError("нужен mxfile с diagram")
        budget = MAX_EXPANDED_BYTES
        for page in document:
            if len(page):
                if len(page) != 1 or (page.text or "").strip():
                    raise ValueError("неверная страница diagram")
                model = page[0]
            else:
                compressed = base64.b64decode((page.text or "").strip(), validate=True)
                inflater = zlib.decompressobj(-15)
                expanded = inflater.decompress(compressed, budget + 1)
                budget -= len(expanded)
                if budget < 0 or not inflater.eof or inflater.unused_data:
                    raise ValueError("слишком большая или неверная сжатая страница")
                model = _parse_xml(unquote(expanded.decode("utf-8"), errors="strict"))
            if model.tag != "mxGraphModel" or len(model.findall("root")) != 1:
                raise ValueError("нужен mxGraphModel с root")
    except (ValueError, UnicodeError, ET.ParseError, zlib.error, binascii.Error):
        raise HTTPException(422, "некорректный draw.io XML: нужен mxfile со страницами diagram") from None


def _saved_diagram() -> Path:
    return config.artifacts_dir() / "test-system" / "Test-System.drawio"


@router.get("/diagram", dependencies=READ, response_class=PlainTextResponse)
def diagram():
    path = _saved_diagram()
    if not path.exists():
        path = ASSETS / "Test-System.drawio"
    try:
        xml = path.read_text(encoding="utf-8")
    except (OSError, UnicodeError):
        raise HTTPException(503, "схема Test System не установлена или недоступна") from None
    return PlainTextResponse(xml, headers={"Cache-Control": "no-store", "X-Content-Type-Options": "nosniff"})


@router.put("/diagram", dependencies=ADMIN)
def save_diagram(body: DiagramUpdate):
    _validate_xml(body.xml)
    path = _saved_diagram()
    temporary = None
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", newline="", dir=path.parent,
                                         prefix=".diagram-", delete=False) as stream:
            temporary = Path(stream.name)
            stream.write(body.xml)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
    except OSError:
        raise HTTPException(503, "не удалось сохранить схему Test System") from None
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)
    return {"ok": True}


def _drawio_root() -> Path:
    return Path(os.environ.get("PORTAL_DRAWIO_DIR", "/opt/portal/drawio"))


def _asset(root: Path, asset: str) -> Path:
    parts = asset.split("/")
    if (not asset or "\\" in asset or ":" in asset
            or any(not part or part.startswith(".") or part.lower() in INTERNAL_FOLDERS for part in parts)):
        raise HTTPException(404, "ресурс не найден")
    root = root.resolve()
    path = root.joinpath(*parts).resolve()
    if not path.is_relative_to(root) or not path.is_file() or path.suffix.lower() not in STATIC_SUFFIXES:
        raise HTTPException(404, "ресурс не найден")
    if any(part.startswith(".") or part.lower() in INTERNAL_FOLDERS for part in path.relative_to(root).parts):
        raise HTTPException(404, "ресурс не найден")
    return path


def _file(path: Path) -> FileResponse:
    headers = {"X-Content-Type-Options": "nosniff"}
    if path.suffix.lower() == ".html":
        headers.update({"Content-Security-Policy": CSP, "Cache-Control": "no-store"})
    return FileResponse(path, headers=headers)


@router.get("/view", dependencies=READ)
def view():
    if not (ASSETS / "viewer.html").is_file() or not (_drawio_root() / "js/viewer-static.min.js").is_file():
        raise HTTPException(503, "локальный просмотр draw.io не установлен: нужны viewer.html и PORTAL_DRAWIO_DIR")
    return _file(ASSETS / "viewer.html")


@router.get("/drawio-viewer/{asset:path}", dependencies=READ)
def viewer_asset(asset: str):
    if asset != "js/viewer-static.min.js" and asset.split("/", 1)[0] not in VIEWER_FOLDERS:
        raise HTTPException(404, "ресурс не найден")
    root = _drawio_root()
    path = _asset(root, asset)
    canonical = path.relative_to(root.resolve()).as_posix()
    if (path.suffix.lower() == ".html" or
            (canonical != "js/viewer-static.min.js" and canonical.split("/", 1)[0] not in VIEWER_FOLDERS)):
        raise HTTPException(404, "ресурс не найден")
    return _file(path)


@router.get("/editor/", dependencies=ADMIN)
@router.get("/editor/{asset:path}", dependencies=ADMIN)
def editor(asset: str = "index.html"):
    root = _drawio_root()
    if not (root / "index.html").is_file():
        raise HTTPException(503, "локальный редактор draw.io не установлен: настройте PORTAL_DRAWIO_DIR")
    return _file(_asset(root, asset or "index.html"))

##
# JS8Net themes: the loader page, the built-in default client, and
# client themes installed from zip files.
#
# Address layout (all on the server's one port):
#   /                      loader page (loader/index.html)
#   /loader/...            loader files
#   /themes/default/...    the built-in client (--webroot, Chris's default)
#   /themes/<id>/...       an installed theme
#   GET  /api/themes       list of themes
#   POST /api/themes       install a theme zip (form field "file")
#
# A theme zip holds theme.json at its top level:
#   {"id": "hud", "name": "HUD", "description": "...", "author": "VA3OSO",
#    "version": "1.0", "entry": "index.html", "screenshots": ["shot1.png"]}
# Installed themes live in <config folder>/themes/<id>/.

import json
import logging
import os
import re
import shutil
import tempfile
import zipfile
from pathlib import Path, PurePosixPath

from aiohttp import web

log = logging.getLogger("js8server.themes")

MAX_ZIP_BYTES = 200 * 1024 * 1024        # size of the uploaded zip
MAX_UNPACKED_BYTES = 400 * 1024 * 1024   # size of everything inside it
ID_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,39}$")

DEFAULT_THEME = {
    "id": "default",
    "name": "Default",
    "description": "Waterfall, band log and heard stations",
    "author": "Chris Olson AC9KH",
    "version": "",
    "entry": "index.html",
    "screenshots": ["/loader/shots/default.png"],
    "builtin": True,
}


class ThemeStore:
    def __init__(self, default_root: Path, themes_dir: Path, loader_root: Path):
        self.default_root = default_root
        self.themes_dir = themes_dir
        self.loader_root = loader_root
        self.themes_dir.mkdir(parents=True, exist_ok=True)

    # ---------- listing ----------
    def _read_meta(self, folder: Path) -> dict | None:
        try:
            meta = json.loads((folder / "theme.json").read_text(encoding="utf-8"))
        except Exception:
            return None
        tid = folder.name
        shots = [f"/themes/{tid}/{s}" for s in meta.get("screenshots", []) if isinstance(s, str)]
        return {
            "id": tid,
            "name": str(meta.get("name") or tid),
            "description": str(meta.get("description") or ""),
            "author": str(meta.get("author") or ""),
            "version": str(meta.get("version") or ""),
            "entry": str(meta.get("entry") or "index.html"),
            "screenshots": shots,
            "builtin": False,
        }

    def list(self) -> list[dict]:
        out = [dict(DEFAULT_THEME)]
        for folder in sorted(self.themes_dir.iterdir()):
            if folder.is_dir() and folder.name != "default" and not folder.name.startswith("."):
                meta = self._read_meta(folder)
                if meta:
                    out.append(meta)
        return out

    # ---------- install ----------
    def install_zip(self, zip_path: Path) -> dict:
        with zipfile.ZipFile(zip_path) as zf:
            names = zf.namelist()
            if "theme.json" not in names:
                raise ValueError("The zip has no theme.json at its top level.")
            try:
                meta = json.loads(zf.read("theme.json").decode("utf-8"))
            except Exception:
                raise ValueError("theme.json is not valid JSON.")
            tid = str(meta.get("id") or "").strip().lower()
            if not ID_RE.match(tid):
                raise ValueError("theme.json needs an \"id\" of lower-case letters, digits, - or _.")
            if tid == "default":
                raise ValueError("\"default\" is the built-in theme's id; pick another.")
            entry = str(meta.get("entry") or "index.html")
            if entry not in names:
                raise ValueError(f"The zip has no {entry} (theme.json \"entry\").")
            total = 0
            for info in zf.infolist():
                p = PurePosixPath(info.filename)
                if p.is_absolute() or ".." in p.parts or "\\" in info.filename or ":" in info.filename:
                    raise ValueError(f"Unsafe path in zip: {info.filename}")
                total += info.file_size
                if total > MAX_UNPACKED_BYTES:
                    raise ValueError("The zip unpacks to more than 400 MB.")
            staging = Path(tempfile.mkdtemp(prefix=f".{tid}-", dir=self.themes_dir))
            try:
                zf.extractall(staging)
                target = self.themes_dir / tid
                if target.exists():
                    shutil.rmtree(target)
                staging.rename(target)
            except Exception:
                shutil.rmtree(staging, ignore_errors=True)
                raise
        log.info("Installed theme %s", tid)
        return self._read_meta(self.themes_dir / tid)

    # ---------- HTTP ----------
    async def handle_list(self, _req: web.Request) -> web.Response:
        return web.json_response(self.list())

    async def handle_install(self, req: web.Request) -> web.Response:
        reader = await req.multipart()
        part = await reader.next()
        while part is not None and part.name != "file":
            part = await reader.next()
        if part is None:
            return web.json_response({"ok": False, "message": "No file sent."}, status=400)
        fd, tmp_name = tempfile.mkstemp(suffix=".zip", dir=self.themes_dir)
        os.close(fd)  # Windows can't reopen or delete a file still held open
        tmp = Path(tmp_name)
        try:
            size = 0
            with tmp.open("wb") as f:
                while chunk := await part.read_chunk(1 << 20):
                    size += len(chunk)
                    if size > MAX_ZIP_BYTES:
                        return web.json_response({"ok": False, "message": "The zip is larger than 200 MB."}, status=400)
                    f.write(chunk)
            try:
                meta = self.install_zip(tmp)
            except zipfile.BadZipFile:
                return web.json_response({"ok": False, "message": "That file is not a zip."}, status=400)
            except ValueError as exc:
                return web.json_response({"ok": False, "message": str(exc)}, status=400)
            return web.json_response({"ok": True, "theme": meta})
        finally:
            tmp.unlink(missing_ok=True)

    async def handle_theme_file(self, req: web.Request) -> web.StreamResponse:
        tid = req.match_info["tid"]
        rel = req.match_info.get("path") or "index.html"
        root = self.default_root if tid == "default" else self.themes_dir / tid
        if tid != "default" and not ID_RE.match(tid):
            raise web.HTTPNotFound()
        try:
            target = (root / rel).resolve()
            target.relative_to(root.resolve())
        except (ValueError, OSError):
            raise web.HTTPNotFound()
        if target.is_dir():
            target = target / "index.html"
        if not target.is_file():
            raise web.HTTPNotFound()
        return web.FileResponse(target, headers={"Cache-Control": "no-cache"})

    def setup(self, app: web.Application):
        app.router.add_get("/api/themes", self.handle_list)
        app.router.add_post("/api/themes", self.handle_install)
        app.router.add_get("/themes/{tid}/{path:.*}", self.handle_theme_file)
        app.router.add_get("/", lambda _r: web.FileResponse(self.loader_root / "index.html",
                                                           headers={"Cache-Control": "no-cache"}))
        app.router.add_static("/loader/", path=self.loader_root, show_index=False)

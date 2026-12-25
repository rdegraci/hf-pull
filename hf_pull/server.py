"""Server: FastAPI create_app wiring for static mounts, Jinja pages, and routes.

Maps model CRUD and status routes to application functions.
User Interface must not touch persistence directly — go through Application.
"""

from __future__ import annotations

import logging
import threading
from pathlib import Path
from typing import Any, Callable
from urllib.parse import quote, urlparse

from fastapi import FastAPI, Form, HTTPException, Request, status
from fastapi.responses import JSONResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from starlette.responses import HTMLResponse, Response

from hf_pull.application.create_model import (
    create_model as app_create_model,
    default_transfer_claims,
)
from hf_pull.application.delete_model import delete_model as app_delete_model
from hf_pull.application.get_model_detail import (
    get_model_detail as app_get_model_detail,
)
from hf_pull.application.get_settings import get_settings as app_get_settings
from hf_pull.application import list_session_logs as list_session_logs_mod
from hf_pull.application.list_models import (
    download_folder as app_download_folder,
    list_models as app_list_models,
)
from hf_pull.application.transfer_claims import (
    DeleteNotConfirmedError,
    ModelBusyError,
    ModelNotFoundError,
    NothingToCancelError,
    TransferClaimError,
    TransferClaims,
)
from hf_pull.application.update_model import update_model as app_update_model
from hf_pull.application.verify_model import verify_model as app_verify_model
from hf_pull.application.update_settings import (
    update_settings as app_update_settings,
)
from hf_pull.infrastructure.download_store import (
    DownloadFolderUnavailableError,
    DownloadStore,
)
from hf_pull.paths import ensure_app_dir, load_operator_config

_log = logging.getLogger(__name__)

WEB_ROOT = Path(__file__).resolve().parent / "web"


class _FolderAvailability:
    """Log once when the download folder goes away and once when it returns."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._unavailable = False

    def mark_unavailable(self, exc: OSError) -> None:
        with self._lock:
            if self._unavailable:
                return
            self._unavailable = True
        _log.warning("download folder unavailable: %s", exc)

    def mark_available(self, folder: Path) -> None:
        with self._lock:
            if not self._unavailable:
                return
            self._unavailable = False
        _log.warning("download folder available again: %s", folder)


_folder_availability = _FolderAvailability()


def _default_store() -> DownloadStore:
    config = load_operator_config()
    try:
        store = DownloadStore(config.dest_dir)
    except OSError as exc:
        _folder_availability.mark_unavailable(exc)
        raise StoreUnavailableError(Path(config.dest_dir), exc) from exc
    _folder_availability.mark_available(store.dest_dir)
    return store


class StoreUnavailableError(OSError):
    """The configured download folder cannot be opened for this request."""

    def __init__(self, folder: Path, cause: OSError) -> None:
        if isinstance(cause, DownloadFolderUnavailableError):
            message = str(cause)
        else:
            reason = cause.strerror or str(cause)
            message = (
                f"Download folder not available: {folder} ({reason}). "
                "Reconnect the drive or fix the folder in Settings."
            )
        super().__init__(message)
        self.folder = folder
        self.message = message


def _same_origin(request: Request) -> bool:
    """Reject cross-origin browser POSTs; allow non-browser clients without Origin."""
    origin = request.headers.get("origin")
    if origin:
        parsed = urlparse(origin)
        if parsed.scheme and parsed.netloc:
            return (
                parsed.scheme == request.url.scheme
                and parsed.netloc == request.headers.get("host", request.url.netloc)
            )
        return False

    referer = request.headers.get("referer")
    if referer:
        parsed = urlparse(referer)
        if parsed.scheme and parsed.netloc:
            return (
                parsed.scheme == request.url.scheme
                and parsed.netloc == request.headers.get("host", request.url.netloc)
            )
    # No Origin/Referer: treat as non-browser (curl, TestClient) — allow.
    return True


def _require_same_origin(request: Request) -> None:
    if not _same_origin(request):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Cross-origin state-changing requests are not allowed",
        )


def _error_redirect(path: str, message: str, *, title: str = "Cannot continue") -> RedirectResponse:
    """Redirect to an HTML page with ``?error=`` for the shared error modal.

    Prefer this over raising HTTPException for browser form posts so the
    operator never lands on a raw JSON error body.
    """
    query = f"error={quote(str(message), safe='')}&error_title={quote(title, safe='')}"
    sep = "&" if "?" in path else "?"
    return RedirectResponse(
        url=f"{path}{sep}{query}",
        status_code=status.HTTP_303_SEE_OTHER,
    )


def _storage_error_redirect(path: str, exc: OSError) -> RedirectResponse:
    """Explain a filesystem failure (e.g. download folder not writable)."""
    where = getattr(exc, "filename", None)
    reason = exc.strerror or str(exc)
    message = (
        f"Cannot write to the download folder: {reason}"
        + (f" ({where})" if where else "")
        + ". Check that the folder exists and that the hf-pull daemon is "
        "allowed to write there."
    )
    return _error_redirect(path, message, title="Storage error")


def create_app(
    *,
    store: Any | None = None,
    claims: TransferClaims | None = None,
    run_download: Callable[..., None] | None = None,
    inventory: Callable[..., list[Any]] | None = None,
    reconcile: Callable[..., list[Any]] | None = None,
    background: bool = True,
) -> FastAPI:
    """Build the FastAPI app.

    Optional ``store`` / ``claims`` / transfer hooks support TestClient smoke
    tests with a temporary library and without live Hub or Uvicorn side effects.
    """
    app = FastAPI(title="hf-pull")
    templates = Jinja2Templates(directory=str(WEB_ROOT / "templates"))
    app.mount(
        "/vendor",
        StaticFiles(directory=str(WEB_ROOT / "vendor")),
        name="vendor",
    )
    app.mount(
        "/static",
        StaticFiles(directory=str(WEB_ROOT / "static")),
        name="static",
    )

    @app.exception_handler(StoreUnavailableError)
    def _store_unavailable(request: Request, exc: StoreUnavailableError) -> Response:
        if request.url.path.startswith("/api/"):
            return JSONResponse(
                {"error": exc.message, "folder": str(exc.folder)},
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            )
        return templates.TemplateResponse(
            request,
            "folder_unavailable.html",
            {"message": exc.message, "folder": str(exc.folder)},
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
        )

    def _store() -> Any:
        return store if store is not None else _default_store()

    def _claims() -> TransferClaims:
        return claims if claims is not None else default_transfer_claims()

    def _command_kwargs() -> dict[str, Any]:
        kwargs: dict[str, Any] = {
            "store": _store(),
            "claims": _claims(),
            "background": background,
        }
        if run_download is not None:
            kwargs["run_download"] = run_download
        if inventory is not None:
            kwargs["inventory"] = inventory
        if reconcile is not None:
            kwargs["reconcile"] = reconcile
        return kwargs

    # Sync handlers: Application inventory/reconcile/store work is blocking.
    # FastAPI runs ``def`` routes in a thread pool so Hub/disk work cannot stall
    # the Uvicorn event loop (StatusPoller, pages, assets on the same worker).

    @app.get("/", response_class=HTMLResponse)
    def model_list_page(request: Request) -> HTMLResponse:
        library = _store()
        models = app_list_models(
            store=library, claims=_claims(), with_verify_estimate=True
        )
        return templates.TemplateResponse(
            request,
            "model_list.html",
            {
                "models": models,
                "download_folder": app_download_folder(store=library),
            },
        )

    @app.get("/models/{repo_id:path}", response_class=HTMLResponse)
    def model_detail_page(
        request: Request,
        repo_id: str,
        panel: str | None = None,
    ) -> HTMLResponse:
        want_panel = str(panel or "").strip().lower() in {"1", "true", "yes"}
        try:
            detail = app_get_model_detail(
                repo_id,
                store=_store(),
                claims=_claims(),
                inventory=inventory,
                reconcile=reconcile,
            )
        except ModelNotFoundError:
            # Missing/deleted models should not dump JSON in the browser —
            # send the operator back to the library list.
            if want_panel:
                raise HTTPException(
                    status_code=status.HTTP_404_NOT_FOUND,
                    detail=f"No library row for {repo_id!r}",
                )
            return RedirectResponse(
                url="/",
                status_code=status.HTTP_303_SEE_OTHER,
            )
        context = {
            "repo_id": detail["repo_id"],
            "files": detail["files"],
            "model": detail,
        }
        if want_panel:
            return templates.TemplateResponse(
                request,
                "model_detail_panel.html",
                context,
            )
        return templates.TemplateResponse(
            request,
            "model_detail.html",
            context,
        )

    @app.post("/models")
    def create_model_form(
        request: Request,
        repo_id: str = Form(...),
        include: str = Form(""),
    ) -> Response:
        _require_same_origin(request)
        normalized = repo_id.strip()
        if not normalized:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="repo_id is required",
            )
        kwargs = _command_kwargs()
        try:
            app_create_model(normalized, include=include, **kwargs)
        except TransferClaimError as exc:
            return _error_redirect("/", str(exc))
        except OSError as exc:
            _log.exception("create failed with storage error repo=%s", normalized)
            return _storage_error_redirect("/", exc)
        # Stay on the model library; the new row appears there (download starts
        # in the background). Do not open the detail page.
        return RedirectResponse(
            url="/",
            status_code=status.HTTP_303_SEE_OTHER,
        )

    @app.post("/models/{repo_id:path}")
    def model_action_form(
        request: Request,
        repo_id: str,
        action: str = Form(...),
        confirmed: str | None = Form(None),
    ) -> Response:
        _require_same_origin(request)
        action_name = action.strip().lower()
        # Update/Delete live on the model library rows; always return there.
        stay_path = "/"

        if action_name == "cancel":
            try:
                _claims().request_cancel(repo_id.strip())
            except NothingToCancelError as exc:
                return _error_redirect(stay_path, str(exc), title="Nothing to cancel")
            return RedirectResponse(
                url=stay_path,
                status_code=status.HTTP_303_SEE_OTHER,
            )

        kwargs = _command_kwargs()

        if action_name == "update":
            try:
                app_update_model(repo_id, **kwargs)
            except ModelNotFoundError as exc:
                return _error_redirect("/", str(exc), title="Model not found")
            except TransferClaimError as exc:
                return _error_redirect(stay_path, str(exc))
            except OSError as exc:
                _log.exception("update failed with storage error repo=%s", repo_id)
                return _storage_error_redirect(stay_path, exc)
            return RedirectResponse(
                url=stay_path,
                status_code=status.HTTP_303_SEE_OTHER,
            )

        if action_name == "verify":
            try:
                app_verify_model(repo_id, **kwargs)
            except ModelNotFoundError as exc:
                return _error_redirect("/", str(exc), title="Model not found")
            except TransferClaimError as exc:
                return _error_redirect(stay_path, str(exc))
            except OSError as exc:
                _log.exception("verify failed with storage error repo=%s", repo_id)
                return _storage_error_redirect(stay_path, exc)
            except Exception as exc:  # noqa: BLE001 — e.g. Hub inventory failure
                _log.exception("verify could not start repo=%s", repo_id)
                return _error_redirect(
                    stay_path, f"Cannot start verify: {exc}", title="Verify error"
                )
            return RedirectResponse(
                url=stay_path,
                status_code=status.HTTP_303_SEE_OTHER,
            )

        if action_name == "delete":
            # Detail form posts after browser confirm(). Treat missing confirmed
            # as True; explicit false-like values reject without deleting.
            if confirmed is None:
                is_confirmed = True
            else:
                is_confirmed = str(confirmed).strip().lower() in {
                    "1",
                    "true",
                    "yes",
                    "on",
                }
            try:
                app_delete_model(
                    repo_id,
                    store=kwargs["store"],
                    claims=kwargs["claims"],
                    confirmed=is_confirmed,
                )
            except DeleteNotConfirmedError as exc:
                return _error_redirect(stay_path, str(exc), title="Error")
            except ModelNotFoundError as exc:
                return _error_redirect("/", str(exc), title="Model not found")
            except ModelBusyError as exc:
                return _error_redirect(stay_path, str(exc))
            except OSError as exc:
                _log.exception("delete failed with storage error repo=%s", repo_id)
                return _storage_error_redirect(stay_path, exc)
            return RedirectResponse(
                url="/",
                status_code=status.HTTP_303_SEE_OTHER,
            )

        return _error_redirect(
            stay_path,
            f"Unknown action {action!r}",
            title="Error",
        )

    @app.get("/settings", response_class=HTMLResponse)
    async def settings_page(
        request: Request,
        saved: str | None = None,
    ) -> HTMLResponse:
        settings = app_get_settings()
        return templates.TemplateResponse(
            request,
            "settings.html",
            {
                "settings": settings,
                "saved": saved in {"1", "true", "yes"},
                "error": None,
            },
        )

    @app.post("/settings")
    async def settings_save(
        request: Request,
        host: str = Form(...),
        port: str = Form(...),
        dest_dir: str = Form(""),
        max_retries: str = Form(...),
        chunk_bytes: str = Form(...),
        size_threshold_bytes: str = Form(...),
        hang_timeout_seconds: str = Form(...),
        hf_token: str | None = Form(None),
        clear_hf_token: str | None = Form(None),
    ) -> Response:
        _require_same_origin(request)
        try:
            app_update_settings(
                host=host,
                port=port,
                dest_dir=dest_dir,
                max_retries=max_retries,
                chunk_bytes=chunk_bytes,
                size_threshold_bytes=size_threshold_bytes,
                hang_timeout_seconds=hang_timeout_seconds,
                hf_token=hf_token,
                clear_hf_token=bool(clear_hf_token),
            )
        except ValueError as exc:
            settings = app_get_settings()
            # Keep the submitted values visible after a validation error.
            settings = {
                **settings,
                "host": host,
                "port": port,
                "dest_dir": dest_dir,
                "max_retries": max_retries,
                "chunk_bytes": chunk_bytes,
                "size_threshold_bytes": size_threshold_bytes,
                "hang_timeout_seconds": hang_timeout_seconds,
            }
            return templates.TemplateResponse(
                request,
                "settings.html",
                {
                    "settings": settings,
                    "saved": False,
                    "error": str(exc),
                },
                status_code=status.HTTP_400_BAD_REQUEST,
            )
        return RedirectResponse(
            url="/settings?saved=1",
            status_code=status.HTTP_303_SEE_OTHER,
        )

    @app.get("/logs", response_class=HTMLResponse)
    async def logs_page(
        request: Request,
        file: str | None = None,
        lines: int | None = None,
    ) -> HTMLResponse:
        app_dir = ensure_app_dir()
        log_files = list_session_logs_mod.list_log_files(app_dir=app_dir)
        selected = (file or "").strip()
        if not selected:
            selected = (
                list_session_logs_mod.default_log_name(app_dir=app_dir) or ""
            )
        if selected:
            tail = list_session_logs_mod.read_log_tail(
                selected,
                app_dir=app_dir,
                lines=lines,
            )
        else:
            tail = list_session_logs_mod.LogTail(
                name="",
                lines=[],
                line_count=0,
                exists=False,
            )
        if lines is None or lines < 1:
            lines_limit = list_session_logs_mod.DEFAULT_TAIL_LINES
        else:
            lines_limit = min(int(lines), list_session_logs_mod.MAX_TAIL_LINES)
        return templates.TemplateResponse(
            request,
            "logs.html",
            {
                "app_dir": str(app_dir),
                "log_files": log_files,
                "selected_name": selected or tail.name,
                "log_lines": tail.lines,
                "line_count": tail.line_count,
                "lines_limit": lines_limit,
                "truncated": tail.truncated,
                "log_exists": tail.exists,
                "error": None,
            },
        )

    @app.get("/api/status")
    def api_status(repo_id: str | None = None) -> JSONResponse:
        library = _store()
        claim_box = _claims()
        models = app_list_models(store=library, claims=claim_box)
        payload: dict[str, Any] = {
            "models": [
                {
                    "repo_id": row["repo_id"],
                    "size_label": row["size_label"],
                    "active": row["active"],
                    "activity": row["activity"],
                    "verify_label": row["verify_label"],
                }
                for row in models
            ],
            "files": [],
        }
        if repo_id:
            try:
                detail = app_get_model_detail(
                    repo_id,
                    store=library,
                    claims=claim_box,
                    inventory=inventory,
                    reconcile=reconcile,
                )
            except ModelNotFoundError as exc:
                raise HTTPException(
                    status_code=status.HTTP_404_NOT_FOUND,
                    detail=str(exc),
                ) from exc
            payload["files"] = [
                {
                    "path": file_row["path"],
                    "progress_label": file_row["progress_label"],
                    "status": file_row["status"],
                    "transfer_path": file_row["transfer_path"],
                    "retry_count": file_row["retry_count"],
                    "verify_label": file_row.get("verify_label", ""),
                }
                for file_row in detail["files"]
            ]
        return JSONResponse(payload)

    # Destructive / state-changing verbs must not be reachable via GET.
    @app.get("/models")
    def models_get_rejected() -> None:
        raise HTTPException(
            status_code=status.HTTP_405_METHOD_NOT_ALLOWED,
            detail="Use POST to create a model",
        )

    return app

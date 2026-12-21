"""HTTP API (FastAPI). Run with:  uvicorn datapilot.api:app --port 8000"""

import logging
import re
import threading
import time
from collections import defaultdict, deque
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Annotated

from fastapi import Depends, FastAPI, File, Form, HTTPException, Request, UploadFile, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from pydantic import BaseModel, Field

from . import __version__
from .assistant import Assistant
from .auth import AuthError, create_token, read_token
from .config import Settings, get_settings
from .knowledge import BINARY_SUFFIXES, SUPPORTED_SUFFIXES, load_document
from .rbac import ROLES, get_role
from .store import AppStore, ConversationNotFoundError, User

log = logging.getLogger("datapilot.api")

MAX_UPLOAD_BYTES = 5 * 1024 * 1024


class LoginRequest(BaseModel):
    username: str = Field(min_length=1, max_length=64)
    password: str = Field(min_length=1, max_length=256)


class AskRequest(BaseModel):
    question: str = Field(min_length=1, max_length=4000)
    conversation_id: str | None = Field(default=None, max_length=64,
                                        description="Continue an earlier conversation")


class RateLimiter:
    """Simple in-memory sliding window: at most `limit` calls per `window_s` per key."""

    def __init__(self, limit: int, window_s: float):
        self.limit, self.window_s = limit, window_s
        self._calls: dict[str, deque[float]] = defaultdict(deque)
        self._lock = threading.Lock()

    def allow(self, key: str) -> bool:
        now = time.monotonic()
        with self._lock:
            calls = self._calls[key]
            while calls and now - calls[0] > self.window_s:
                calls.popleft()
            if len(calls) >= self.limit:
                return False
            calls.append(now)
            return True


class AppState:
    def __init__(self, settings: Settings):
        self.settings = settings
        self.store = AppStore(settings.app_db_path)
        self.assistant = Assistant(settings, self.store)
        self.login_limiter = RateLimiter(10, 60)   # per client address
        self.ask_limiter = RateLimiter(30, 60)     # per user


def create_app(settings: Settings | None = None) -> FastAPI:
    state: dict[str, AppState] = {}

    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        state["app"] = AppState(settings or get_settings())
        yield
        state.clear()

    app = FastAPI(title="DataPilot API", version=__version__, lifespan=lifespan)
    bearer = HTTPBearer(auto_error=False)

    def get_state() -> AppState:
        return state["app"]

    def current_user(
        credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(bearer)],
        app_state: Annotated[AppState, Depends(get_state)],
    ) -> User:
        if credentials is None:
            raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Not logged in.",
                                headers={"WWW-Authenticate": "Bearer"})
        try:
            claims = read_token(credentials.credentials, app_state.settings.jwt_secret)
        except AuthError as exc:
            raise HTTPException(status.HTTP_401_UNAUTHORIZED, str(exc),
                                headers={"WWW-Authenticate": "Bearer"}) from None
        # Re-read the user so deleted users or role changes take effect immediately.
        user = app_state.store.get_user(claims["sub"])
        if user is None:
            raise HTTPException(status.HTTP_401_UNAUTHORIZED, "This account no longer exists.")
        return user

    def admin_user(user: Annotated[User, Depends(current_user)]) -> User:
        if not get_role(user.role).manage:
            raise HTTPException(status.HTTP_403_FORBIDDEN, "Only admins can do this.")
        return user

    @app.get("/health")
    def health(app_state: Annotated[AppState, Depends(get_state)]) -> dict:
        return {"status": "ok", "version": __version__,
                "ai_model": app_state.assistant.llm.model if app_state.assistant.llm.available
                else None,
                "documents": len(app_state.assistant.kb.documents)}

    @app.post("/auth/login")
    def login(body: LoginRequest, request: Request,
              app_state: Annotated[AppState, Depends(get_state)]) -> dict:
        client = request.client.host if request.client else "unknown"
        if not app_state.login_limiter.allow(client):
            raise HTTPException(status.HTTP_429_TOO_MANY_REQUESTS,
                                "Too many login attempts. Wait a minute and try again.")
        user = app_state.store.authenticate(body.username, body.password)
        if user is None:
            raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Wrong username or password.")
        token = create_token(user, app_state.settings.jwt_secret,
                             app_state.settings.jwt_ttl_minutes)
        return {"access_token": token, "token_type": "bearer",
                "expires_in": app_state.settings.jwt_ttl_minutes * 60,
                "username": user.username, "role": user.role}

    @app.get("/me")
    def me(user: Annotated[User, Depends(current_user)],
           app_state: Annotated[AppState, Depends(get_state)]) -> dict:
        role = get_role(user.role)
        return {"username": user.username, "role": role.name,
                "role_description": role.description, "can_manage": role.manage,
                "examples": list(role.examples),
                "ai_enabled": app_state.assistant.llm.available,
                "spent_today_usd": app_state.store.spent_today(user.username),
                "daily_budget_usd": app_state.settings.daily_budget_usd}

    @app.post("/ask")
    def ask(body: AskRequest, user: Annotated[User, Depends(current_user)],
            app_state: Annotated[AppState, Depends(get_state)]) -> dict:
        if not app_state.ask_limiter.allow(user.username):
            raise HTTPException(status.HTTP_429_TOO_MANY_REQUESTS,
                                "Too many questions in a short time. Wait a minute.")
        try:
            return app_state.assistant.ask(user, body.question, body.conversation_id).to_dict()
        except ConversationNotFoundError:
            raise HTTPException(status.HTTP_404_NOT_FOUND, "Conversation not found.") from None

    @app.get("/conversations")
    def conversations(user: Annotated[User, Depends(current_user)],
                      app_state: Annotated[AppState, Depends(get_state)]) -> list[dict]:
        return app_state.store.list_conversations(user.username)

    @app.get("/conversations/{conversation_id}")
    def conversation(conversation_id: str, user: Annotated[User, Depends(current_user)],
                     app_state: Annotated[AppState, Depends(get_state)]) -> dict:
        try:
            return app_state.store.get_conversation(conversation_id, user.username)
        except ConversationNotFoundError:
            raise HTTPException(status.HTTP_404_NOT_FOUND, "Conversation not found.") from None

    @app.delete("/conversations/{conversation_id}", status_code=status.HTTP_204_NO_CONTENT)
    def delete_conversation(conversation_id: str, user: Annotated[User, Depends(current_user)],
                            app_state: Annotated[AppState, Depends(get_state)]) -> None:
        try:
            app_state.store.delete_conversation(conversation_id, user.username)
        except ConversationNotFoundError:
            raise HTTPException(status.HTTP_404_NOT_FOUND, "Conversation not found.") from None

    @app.get("/schema")
    def schema(user: Annotated[User, Depends(current_user)],
               app_state: Annotated[AppState, Depends(get_state)]) -> dict:
        from .db import table_columns

        role = get_role(user.role)
        tables = table_columns(app_state.settings.data_db_path)
        return {t: role.visible_columns(t, cols) for t, cols in tables.items()
                if role.can_read_table(t)}

    @app.get("/documents")
    def documents(user: Annotated[User, Depends(current_user)],
                  app_state: Annotated[AppState, Depends(get_state)]) -> list[dict]:
        return [{"id": d.doc_id, "title": d.title, "roles": list(d.roles)}
                for d in app_state.assistant.kb.list_documents(user.role)]

    @app.post("/documents", status_code=status.HTTP_201_CREATED)
    async def upload_document(
        _admin: Annotated[User, Depends(admin_user)],
        app_state: Annotated[AppState, Depends(get_state)],
        file: Annotated[UploadFile, File()],
        title: Annotated[str, Form(max_length=200)] = "",
        roles: Annotated[str, Form(description="Comma-separated roles")] = "",
    ) -> dict:
        name = Path(file.filename or "").name
        suffix = Path(name).suffix.lower()
        if suffix not in SUPPORTED_SUFFIXES:
            raise HTTPException(status.HTTP_400_BAD_REQUEST,
                                "Upload a .md, .txt, .pdf or .docx file.")
        role_list = [r.strip().lower() for r in roles.split(",") if r.strip()] or list(ROLES)
        unknown = [r for r in role_list if r not in ROLES]
        if unknown:
            raise HTTPException(status.HTTP_400_BAD_REQUEST, f"Unknown roles: {unknown}")
        content = await file.read(MAX_UPLOAD_BYTES + 1)
        if len(content) > MAX_UPLOAD_BYTES:
            raise HTTPException(413, "Files must be under 5 MB.")

        safe_stem = re.sub(r"[^A-Za-z0-9_-]+", "_", Path(name).stem).strip("_")[:60] or "document"
        uploads = app_state.settings.uploads_dir
        uploads.mkdir(parents=True, exist_ok=True)
        target = uploads / f"{safe_stem}{suffix}"
        counter = 1
        while target.exists():
            counter += 1
            target = uploads / f"{safe_stem}_{counter}{suffix}"
        # Word/PDF files keep their own title unless the uploader gave one.
        chosen_title = title.strip() or (None if suffix in BINARY_SUFFIXES
                                         else safe_stem.replace("_", " ").title())
        header = ("---\n" + (f"title: {chosen_title}\n" if chosen_title else "")
                  + f"roles: [{', '.join(role_list)}]\n---\n")
        if suffix in BINARY_SUFFIXES:
            target.write_bytes(content)
            target.with_suffix(".roles").write_text(header, encoding="utf-8")
        else:
            text = content.decode("utf-8", errors="replace")
            if text.lstrip().startswith("---"):  # drop any header in the upload itself
                parts = text.lstrip().split("---", 2)
                text = parts[2] if len(parts) == 3 else text
            target.write_text(header + "\n" + text.strip() + "\n", encoding="utf-8")
        try:
            doc = load_document(target, f"{uploads.name}/{target.name}")
        except Exception as exc:
            target.unlink(missing_ok=True)
            target.with_suffix(".roles").unlink(missing_ok=True)
            raise HTTPException(status.HTTP_400_BAD_REQUEST,
                                f"Could not read the file: {exc}") from None
        app_state.assistant.kb.reload()
        return {"id": doc.doc_id, "title": doc.title, "roles": list(doc.roles)}

    @app.get("/admin/usage")
    def usage(_admin: Annotated[User, Depends(admin_user)],
              app_state: Annotated[AppState, Depends(get_state)], days: int = 30) -> dict:
        return app_state.store.usage_summary(days=max(1, min(days, 365)))

    @app.get("/admin/users")
    def users(_admin: Annotated[User, Depends(admin_user)],
              app_state: Annotated[AppState, Depends(get_state)]) -> list[dict]:
        return [{"username": u.username, "role": u.role} for u in app_state.store.list_users()]

    return app


app = create_app()

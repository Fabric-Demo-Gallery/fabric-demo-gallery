"""Authenticated, size-limited and rate-limited Fabby endpoint."""

import asyncio
import hashlib
import logging
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from fastapi.routing import APIRoute
from starlette.exceptions import HTTPException as StarletteHTTPException

from app import auth
from app.config import Settings, get_settings
from app.fabby import MAX_BODY_BYTES, ChatRequest, ChatResponse, FabbyError, chat
from app.fabby_limits import SlidingWindowLimiter, rate_limit_path

logger = logging.getLogger(__name__)
REQUEST_TIMEOUT_SECONDS = 40
BODY_TIMEOUT_SECONDS = 10
_model_slots = asyncio.Semaphore(2)


class BoundedChatRoute(APIRoute):
    async def handle(self, scope, receive, send):
        try:
            await super().handle(scope, receive, send)
        except StarletteHTTPException as exc:
            response = JSONResponse(
                status_code=exc.status_code, content={"detail": exc.detail},
                headers={**(exc.headers or {}), "Cache-Control": "no-store"},
            )
            await response(scope, receive, send)

    def get_route_handler(self):
        handler = super().get_route_handler()

        async def read_and_handle(request: Request):
            content_length = request.headers.get("content-length")
            if content_length:
                try:
                    length = int(content_length)
                except ValueError:
                    raise HTTPException(400, "Invalid request size.") from None
                if length < 0:
                    raise HTTPException(400, "Invalid request size.")
                if length > MAX_BODY_BYTES:
                    raise HTTPException(413, "Conversation payload is too large.")
            if request.headers.get("content-encoding", "identity") != "identity":
                raise HTTPException(415, "Compressed requests are not supported.")
            if request.headers.get("content-type", "").split(";")[0].strip().lower() != "application/json":
                raise HTTPException(415, "Use application/json.")
            body = bytearray()
            try:
                async with asyncio.timeout(BODY_TIMEOUT_SECONDS):
                    async for chunk in request.stream():
                        if len(body) + len(chunk) > MAX_BODY_BYTES:
                            raise HTTPException(413, "Conversation payload is too large.")
                        body.extend(chunk)
            except TimeoutError:
                raise HTTPException(408, "Chat request took too long to arrive.") from None
            # Starlette's cached body lets FastAPI parse only after the size check.
            request._body = bytes(body)
            return await handler(request)

        async def bounded_handler(request: Request):
            try:
                # Includes upload, authentication, quota storage, credentials and model.
                async with asyncio.timeout(REQUEST_TIMEOUT_SECONDS):
                    response = await read_and_handle(request)
            except TimeoutError:
                response = JSONResponse(
                    status_code=504, content={"detail": "Fabby took too long to respond. Please try again."},
                )
            except StarletteHTTPException as exc:
                response = JSONResponse(
                    status_code=exc.status_code, content={"detail": exc.detail}, headers=exc.headers,
                )
            except RecursionError:
                response = JSONResponse(status_code=400, content={"detail": "Invalid chat request."})
            except RequestValidationError as exc:
                # FastAPI's default validation errors echo input, which may be a secret.
                malformed = any(error.get("type") == "json_invalid" for error in exc.errors())
                response = JSONResponse(
                    status_code=400 if malformed else 422,
                    content={"detail": "Invalid chat request. Use alternating nonblank user/assistant messages (1–12, ending in user; 4,000 characters each, 12,000 total) and a local pathname."},
                )
            except Exception as exc:
                logger.warning("Fabby request failure: %s", type(exc).__name__)
                response = JSONResponse(
                    status_code=500, content={"detail": "Fabby is temporarily unavailable. Please try again."},
                )
            response.headers["Cache-Control"] = "no-store"
            return response

        return bounded_handler


def verified_user_hash(claims: dict) -> str:
    identities = []
    for claim in ("tid", "oid"):
        value = claims.get(claim)
        if not isinstance(value, str) or str(UUID(value)) != value.lower():
            raise ValueError("Missing or invalid delegated identity")
        identities.append(value.lower())
    tenant, user = identities
    scope = claims.get("scp")
    if not isinstance(scope, str) or not scope.strip() or claims.get("idtyp") == "app":
        raise ValueError("A delegated user token is required")
    issuers = {
        "1.0": f"https://sts.windows.net/{tenant}/",
        "2.0": f"https://login.microsoftonline.com/{tenant}/v2.0",
    }
    version = claims.get("ver")
    issuer = claims.get("iss")
    if not isinstance(issuer, str) or issuer.lower() not in issuers.values() or (
        version is not None and issuers.get(version) != issuer.lower()
    ):
        raise ValueError("Issuer does not match the token tenant and version")
    return hashlib.sha256(f"{tenant}:{user}".encode("ascii")).hexdigest()


async def require_fabby_user(request: Request) -> None:
    """Never inherit the job-auth helper's permissive local development fallback."""
    authorization = request.headers.get("authorization")
    token = None
    if authorization is None:
        if auth.is_production():
            raise HTTPException(
                401, "Sign in to use Fabby.", headers={"WWW-Authenticate": "Bearer"},
            )
    else:
        parts = authorization.split()
        if len(parts) != 2 or parts[0].lower() != "bearer":
            raise HTTPException(
                401, "Sign in to use Fabby.", headers={"WWW-Authenticate": "Bearer"},
            )
        token = parts[1]
    try:
        async with asyncio.timeout(12):
            if token is None:
                token = await asyncio.to_thread(
                    auth._get_az_cli_token, "https://api.fabric.microsoft.com",
                )
            if not isinstance(token, str) or not token or len(token) > 16_384:
                raise ValueError("Invalid sign-in token")
            claims = await asyncio.to_thread(auth._verify_token, token)
        request.state.fabby_user_hash = verified_user_hash(claims)
    except Exception as exc:
        logger.warning("Fabby authentication failure: %s", type(exc).__name__)
        raise HTTPException(
            401, "Invalid or expired sign-in token. Please sign out and sign in again.",
            headers={"WWW-Authenticate": "Bearer"},
        ) from None


router = APIRouter(prefix="/api/fabby", tags=["fabby"], route_class=BoundedChatRoute)


@router.post("/chat", response_model=ChatResponse, dependencies=[Depends(require_fabby_user)])
async def fabby_chat(
    body: ChatRequest,
    request: Request,
    settings: Settings = Depends(get_settings),
):
    if not settings.fabby_enabled:
        raise HTTPException(503, "Fabby is temporarily disabled by the gallery administrator.")
    # No wait queue: acquire cannot yield while a permit is available.
    if _model_slots.locked():
        raise HTTPException(503, "Fabby is busy. Please try again shortly.", headers={"Retry-After": "1"})
    async with _model_slots:
        try:
            limiter = SlidingWindowLimiter(rate_limit_path(settings.fabby_rate_limit_path))
            retry_after = await asyncio.to_thread(limiter.consume, request.state.fabby_user_hash)
        except Exception as exc:
            logger.warning("Fabby rate limit storage failure: %s", type(exc).__name__)
            raise HTTPException(
                503, "Fabby is temporarily unavailable. Please try again shortly.",
                headers={"Retry-After": "1"},
            ) from None
        if retry_after:
            raise HTTPException(
                429, "Fabby's per-user message limit was reached. Please wait before trying again.",
                headers={"Retry-After": str(retry_after)},
            )
        try:
            return await chat(body, settings)
        except FabbyError as exc:
            headers = {"Retry-After": "60"} if exc.status_code == 429 else None
            raise HTTPException(exc.status_code, exc.detail, headers=headers) from None

import os
import time
from enum import IntEnum
from hmac import digest
from secrets import compare_digest, token_hex

from fastapi import HTTPException, Request


class Role(IntEnum):
    viewer = 1
    operator = 2
    admin = 3


DEMO_USERS = {"local-operator": Role.operator, "local-colleague": Role.operator, "local-viewer": Role.viewer}
SESSION_COOKIE = "ilfa_session"
SESSION_SECONDS = 8 * 60 * 60


def production_enabled() -> bool:
    return os.environ.get("ILFA_PRODUCTION") == "1"


def demo_enabled() -> bool:
    return not production_enabled() and os.environ.get("ILFA_LOCAL_SESSIONS") == "1"


def check_proxy(request: Request) -> None:
    secret = os.environ.get("ILFA_PROXY_TOKEN", "")
    supplied = request.headers.get("Authorization", "")
    if len(secret) < 32 or not compare_digest(supplied.encode(), f"Bearer {secret}".encode()):
        raise HTTPException(401, "Требуется вход")


def check_origin(request: Request) -> None:
    if request.method not in {"GET", "HEAD", "OPTIONS"}:
        origin = os.environ.get("ILFA_PUBLIC_ORIGIN")
        if not origin or request.headers.get("Origin") != origin:
            raise HTTPException(403, "Недопустимый источник запроса")


def signature(value: str) -> str:
    return digest(os.environ["ILFA_PROXY_TOKEN"].encode(), f"ilfa-session:{value}".encode(), "sha256").hex()


def issue_session(user: str) -> str:
    value = f"{user}.{int(time.time()) + SESSION_SECONDS}.{token_hex(16)}"
    return f"{value}.{signature(value)}"


def demo_identity(request: Request) -> str:
    token = request.cookies.get(SESSION_COOKIE, "")
    value, _, supplied = token.rpartition(".")
    user, _, verified = value.partition(".")
    expiry, _, nonce = verified.partition(".")
    if (user not in DEMO_USERS or len(expiry) != 10 or not expiry.isascii() or not expiry.isdecimal()
            or len(nonce) != 32 or int(expiry) <= time.time()
            or not compare_digest(signature(value).encode(), supplied.encode())):
        raise HTTPException(401, "Выберите демонстрационную учётную запись")
    return user


def require_role(minimum: Role):
    async def authorize(request: Request) -> Role:
        check_proxy(request)
        if production_enabled():
            from app.core.staff import identity

            account = await identity(request)
            actor = str(account["id"])
            role = Role[account["role"]]
            request.state.employee_login = account["login"]
            request.state.password_change_required = account["temporary"]
            if account["temporary"] and request.url.path != "/api/v1/session":
                raise HTTPException(403, "Смените временный пароль")
        elif demo_enabled():
            actor = demo_identity(request)
            role = DEMO_USERS[actor]
        else:
            actor = request.headers.get("X-Ilfa-User")
            role = Role.__members__.get(request.headers.get("X-Ilfa-Role", ""))
        if role is None or role < minimum:
            raise HTTPException(403, "Недостаточно прав")
        check_origin(request)
        request.state.actor = actor
        return role

    return authorize

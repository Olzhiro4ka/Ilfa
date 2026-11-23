import os
from enum import IntEnum
from secrets import compare_digest

from fastapi import HTTPException, Request


class Role(IntEnum):
    viewer = 1
    operator = 2
    admin = 3


def require_role(minimum: Role):
    def authorize(request: Request) -> Role:
        secret = os.environ.get("ILFA_PROXY_TOKEN", "")
        supplied = request.headers.get("Authorization", "")
        if len(secret) < 32 or not compare_digest(supplied.encode(), f"Bearer {secret}".encode()):
            raise HTTPException(401, "Требуется вход")
        role = Role.__members__.get(request.headers.get("X-Ilfa-Role", ""))
        if role is None or role < minimum:
            raise HTTPException(403, "Недостаточно прав")
        if request.method not in {"GET", "HEAD", "OPTIONS"}:
            origin = os.environ.get("ILFA_PUBLIC_ORIGIN")
            if not origin or request.headers.get("Origin") != origin:
                raise HTTPException(403, "Недопустимый источник запроса")
        return role

    return authorize

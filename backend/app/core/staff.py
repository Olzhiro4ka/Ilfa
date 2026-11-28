import asyncio
import os
from datetime import datetime
from hashlib import sha256
from pathlib import Path
from secrets import token_urlsafe
from threading import BoundedSemaphore
from typing import Literal
from uuid import UUID, uuid4

from argon2 import PasswordHasher
from argon2.exceptions import VerifyMismatchError
from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response
from pydantic import AwareDatetime, BaseModel, Field
from sqlalchemy import text

from app.core.auth import (
    SESSION_COOKIE,
    SESSION_SECONDS,
    Role,
    check_origin,
    check_proxy,
    production_enabled,
    require_role,
)
from app.db.database import engine

router = APIRouter(prefix="/api/v1")
hasher = PasswordHasher()
dummy_hash = hasher.hash(token_urlsafe(32))
temporary_file = Path("/var/lib/ilfa/bootstrap/admin-password")
account_lock = "SELECT pg_advisory_xact_lock(111001)"
login_capacity = BoundedSemaphore(2)


async def connection():
    db = engine()
    try:
        async with db.begin() as conn:
            yield conn
    finally:
        await db.dispose()


def production_request(request: Request):
    check_proxy(request)
    check_origin(request)
    if not production_enabled():
        raise HTTPException(404, "Встроенный вход отключён")


def token_hash(token: str) -> str:
    return sha256(token.encode()).hexdigest()


async def identity(request: Request):
    db = engine()
    try:
        async with db.connect() as conn:
            account = (await conn.execute(text("""
                SELECT a.id, a.login, a.role, a.temporary FROM staff_sessions s
                JOIN staff_accounts a ON a.id = s.employee_id
                WHERE s.token_hash = :token AND s.expires_at > now() AND NOT a.blocked
            """), {"token": token_hash(request.cookies.get(SESSION_COOKIE, ""))})).mappings().first()
    finally:
        await db.dispose()
    if account is None:
        raise HTTPException(401, "Требуется вход")
    return account


async def audit(conn, actor, action, subject, request_id=None, result="success"):
    await conn.execute(text("""
        INSERT INTO staff_audit (actor, action, entity_id, request_id, result)
        VALUES (:actor, :action, :subject, :request_id, :result)
    """), dict(actor=str(actor), action=action, subject=subject, request_id=request_id, result=result))


async def bootstrap(*, recover=False):
    db = engine()
    try:
        async with db.begin() as conn:
            await conn.execute(text(account_lock))
            existing = (await conn.execute(text("""
                SELECT temporary FROM staff_accounts WHERE login = 'admin'
            """))).mappings().first()
            if recover and existing is None:
                raise RuntimeError("Original administrator account is missing")
            if existing is not None and not recover:
                if not existing["temporary"]:
                    temporary_file.unlink(missing_ok=True)
                return
            if not recover and await conn.scalar(text("SELECT EXISTS (SELECT 1 FROM staff_accounts)")):
                return
            password = token_urlsafe(24)
            pending = temporary_file.with_suffix(".pending")
            pending.unlink(missing_ok=True)
            fd = os.open(pending, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            with os.fdopen(fd, "w") as handle:
                handle.write(password + "\n")
                handle.flush()
                os.fsync(handle.fileno())
            pending.replace(temporary_file)
            encoded = await asyncio.to_thread(hasher.hash, password)
            if recover:
                employee = await conn.scalar(text("""
                    UPDATE staff_accounts SET password_hash = :password, role = 'admin',
                        blocked = false, temporary = true, temporary_used = false WHERE login = 'admin' RETURNING id
                """), {"password": encoded})
                await revoke(conn, employee)
            else:
                employee = uuid4()
                await conn.execute(text("""
                    INSERT INTO staff_accounts (id, login, password_hash, role)
                    VALUES (:id, 'admin', :password, 'admin')
                """), {"id": employee, "password": encoded})
            await audit(conn, "system", "staff.recover" if recover else "staff.bootstrap", employee)
    finally:
        await db.dispose()


class LoginMode(BaseModel):
    mode: Literal["staff", "demo", "external"]


@router.get("/session/mode", response_model=LoginMode)
def login_mode(request: Request):
    from app.core.auth import demo_enabled

    check_proxy(request)
    return {"mode": "staff" if production_enabled() else "demo" if demo_enabled() else "external"}


class Employee(BaseModel):
    id: UUID
    login: str
    role: Literal["admin", "operator", "viewer"]
    blocked: bool
    temporary: bool


class TemporaryPassword(BaseModel):
    id: UUID
    temporary_password: str


class Revocation(BaseModel):
    revoked: bool
    temporary_password: str | None = None


class AuditEntry(BaseModel):
    id: int
    actor: str
    login: str | None
    action: str
    entity_id: UUID
    request_id: UUID | None
    occurred_at: datetime
    result: str
    details: dict[str, int]


class Credentials(BaseModel):
    login: str = Field(max_length=64)
    password: str = Field(max_length=256)


class PasswordChange(BaseModel):
    current_password: str = Field(max_length=256)
    password: str = Field(min_length=12, max_length=256)


class AccountCreate(BaseModel):
    login: str = Field(pattern=r"^[a-z][a-z0-9._-]{1,63}$")
    role: Literal["admin", "operator", "viewer"]


class AccountUpdate(BaseModel):
    role: Literal["admin", "operator", "viewer"]
    blocked: bool


async def verified(encoded, password):
    try:
        return await asyncio.to_thread(hasher.verify, encoded, password)
    except VerifyMismatchError:
        return False


async def revoke(conn, employee):
    await conn.execute(text("DELETE FROM staff_sessions WHERE employee_id = :id"), {"id": employee})


async def admit_login():
    if not login_capacity.acquire(blocking=False):
        raise HTTPException(429, "Повторите вход через несколько минут")
    try:
        yield
    finally:
        login_capacity.release()


async def check_login_limit(conn, login_hash):
    attempts = await conn.scalar(text("""
        SELECT count(*) FROM staff_login_attempts
        WHERE login_hash = :login AND attempted_at >= now() - interval '5 minutes'
    """), {"login": login_hash})
    if attempts >= 15:
        raise HTTPException(429, "Повторите вход через несколько минут")


@router.post("/session/login", dependencies=[
    Depends(production_request), Depends(admit_login, scope="function"),
])
async def login(body: Credentials, request: Request, response: Response):
    db = engine()
    account = None
    authenticated = False
    login_name = body.login.lower()
    login_hash = token_hash(login_name)
    try:
        async with db.connect() as conn:
            await check_login_limit(conn, login_hash)
            encoded = await conn.scalar(text("""
                SELECT password_hash FROM staff_accounts WHERE login = :login
            """), {"login": login_name})
        matches = await verified(encoded or dummy_hash, body.password)

        async with db.begin() as conn:
            # Recheck access and the password hash after verification, inside the write transaction.
            await conn.execute(text(account_lock))
            await check_login_limit(conn, login_hash)
            await conn.execute(text("""
                DELETE FROM staff_login_attempts WHERE attempted_at < now() - interval '5 minutes'
            """))
            account = (await conn.execute(text("""
                SELECT * FROM staff_accounts WHERE login = :login
            """), {"login": login_name})).mappings().first()
            if (matches and account is not None and account["password_hash"] == encoded
                    and not account["blocked"] and not account["temporary_used"]):
                if account["temporary"]:
                    await conn.execute(text("""
                        UPDATE staff_accounts SET temporary_used = true WHERE id = :id
                    """), {"id": account["id"]})
                await conn.execute(text("DELETE FROM staff_sessions WHERE expires_at <= now()"))
                await conn.execute(text("DELETE FROM staff_login_attempts WHERE login_hash = :login"), {
                    "login": login_hash,
                })
                token = token_urlsafe(32)
                await conn.execute(text("""
                    INSERT INTO staff_sessions (token_hash, employee_id, expires_at)
                    VALUES (:token, :id, now() + make_interval(secs => :seconds))
                """), {"token": token_hash(token), "id": account["id"], "seconds": SESSION_SECONDS})
                await audit(conn, account["id"], "staff.login", account["id"], request.state.request_id)
                authenticated = True
            else:
                await conn.execute(text("""
                    INSERT INTO staff_login_attempts (login_hash) VALUES (:login)
                """), {"login": login_hash})
                await audit(conn, "system", "staff.login", UUID(int=0), request.state.request_id, "denied")
    finally:
        await db.dispose()
    if not authenticated:
        raise HTTPException(401, "Неверный логин или пароль")
    response.set_cookie(
        SESSION_COOKIE, token, max_age=SESSION_SECONDS, httponly=True,
        secure=os.environ["ILFA_PUBLIC_ORIGIN"].startswith("https://"),
        samesite="strict", path="/api/v1",
    )
    response.headers["Cache-Control"] = "no-store"
    return {"password_change_required": account["temporary"]}


@router.post("/session/logout", dependencies=[Depends(production_request)])
async def logout(request: Request, response: Response, conn=Depends(connection, scope="function")):
    await conn.execute(text("DELETE FROM staff_sessions WHERE token_hash = :token"), {
        "token": token_hash(request.cookies.get(SESSION_COOKIE, "")),
    })
    response.delete_cookie(SESSION_COOKIE, path="/api/v1")
    return {"signed_out": True}


@router.post("/session/password", dependencies=[Depends(production_request)])
async def change_password(body: PasswordChange, request: Request, conn=Depends(connection, scope="function")):
    await conn.execute(text(account_lock))
    employee = (await identity(request))["id"]
    account = (await conn.execute(text("SELECT * FROM staff_accounts WHERE id = :id"), {
        "id": employee,
    })).mappings().one()
    if not await verified(account["password_hash"], body.current_password):
        raise HTTPException(401, "Неверный текущий пароль")
    if body.current_password == body.password:
        raise HTTPException(422, "Задайте новый пароль")
    await conn.execute(text("""
        UPDATE staff_accounts SET password_hash = :password, temporary = false, temporary_used = false WHERE id = :id
    """), {"id": employee, "password": await asyncio.to_thread(hasher.hash, body.password)})
    await revoke(conn, employee)
    await audit(conn, employee, "staff.password", employee, request.state.request_id)
    # The startup check also removes this file if the process exits after the commit.
    await conn.commit()
    if account["login"] == "admin":
        temporary_file.unlink(missing_ok=True)
    return {"signed_out": True}


admin = [Depends(production_request), Depends(require_role(Role.admin))]


async def lock_admin(conn, request):
    await conn.execute(text(account_lock))
    account = await identity(request)
    if account["temporary"] or account["role"] != "admin":
        raise HTTPException(403, "Недостаточно прав")


@router.get("/staff", dependencies=admin, response_model=list[Employee])
async def list_staff(conn=Depends(connection, scope="function")):
    return (await conn.execute(text("""
        SELECT id, login, role, blocked, temporary FROM staff_accounts ORDER BY login
    """))).mappings().all()


@router.post("/staff", dependencies=admin, status_code=201, response_model=TemporaryPassword)
async def create_staff(body: AccountCreate, request: Request, response: Response, conn=Depends(connection, scope="function")):
    await lock_admin(conn, request)
    employee = uuid4()
    password = token_urlsafe(24)
    created = await conn.scalar(text("""
        INSERT INTO staff_accounts (id, login, role, password_hash)
        VALUES (:id, :login, :role, :encoded) ON CONFLICT (login) DO NOTHING RETURNING id
    """), dict(id=employee, **body.model_dump(), encoded=await asyncio.to_thread(hasher.hash, password)))
    if not created:
        raise HTTPException(409, "Логин уже используется")
    await audit(conn, request.state.actor, "staff.create", employee, request.state.request_id)
    response.headers["Cache-Control"] = "no-store"
    return {"id": employee, "temporary_password": password}


@router.patch("/staff/{employee}", dependencies=admin)
async def update_staff(employee: UUID, body: AccountUpdate, request: Request, conn=Depends(connection, scope="function")):
    await lock_admin(conn, request)
    account = (await conn.execute(text("SELECT * FROM staff_accounts WHERE id = :id"), {
        "id": employee,
    })).mappings().first()
    if account is None:
        raise HTTPException(404, "Сотрудник не найден")
    if account["role"] == "admin" and not account["blocked"] and (body.blocked or body.role != "admin"):
        remaining = await conn.scalar(text("""
            SELECT count(*) FROM staff_accounts WHERE role = 'admin' AND NOT blocked AND id <> :id
        """), {"id": employee})
        if not remaining:
            raise HTTPException(409, "Требуется хотя бы один активный администратор")
    await conn.execute(text("""
        UPDATE staff_accounts SET role = :role, blocked = :blocked WHERE id = :id
    """), {"id": employee, **body.model_dump()})
    await revoke(conn, employee)
    await audit(conn, request.state.actor, "staff.update", employee, request.state.request_id)
    return {"updated": True}


@router.post("/staff/{employee}/{operation}", dependencies=admin, response_model=Revocation)
async def staff_operation(
    employee: UUID, operation: Literal["reset-password", "revoke-sessions"],
    request: Request, response: Response, conn=Depends(connection, scope="function"),
):
    await lock_admin(conn, request)
    if not await conn.scalar(text("SELECT id FROM staff_accounts WHERE id = :id"), {"id": employee}):
        raise HTTPException(404, "Сотрудник не найден")
    result = {"revoked": True}
    if operation == "reset-password":
        password = token_urlsafe(24)
        await conn.execute(text("""
            UPDATE staff_accounts SET password_hash = :encoded, temporary = true, temporary_used = false WHERE id = :id
        """), {"id": employee, "encoded": await asyncio.to_thread(hasher.hash, password)})
        result["temporary_password"] = password
    await revoke(conn, employee)
    await audit(conn, request.state.actor, f"staff.{operation}", employee, request.state.request_id)
    response.headers["Cache-Control"] = "no-store"
    return result


@router.get("/staff-audit", dependencies=admin, response_model=list[AuditEntry])
async def list_audit(
    start: AwareDatetime | None = None, end: AwareDatetime | None = None, actor: str | None = None,
    action: str | None = None, entity: UUID | None = None, result: str | None = None,
    limit: int = Query(50, ge=1, le=200), offset: int = Query(0, ge=0), conn=Depends(connection, scope="function"),
):
    predicates = [
        (column, operator, name, value) for column, operator, name, value in [
            ("occurred_at", ">=", "start", start), ("occurred_at", "<", "end", end),
            ("actor", "=", "actor", actor), ("action", "=", "action", action),
            ("entity_id", "=", "entity", entity), ("result", "=", "result", result),
        ] if value is not None
    ]
    where = " AND ".join(f"a.{column} {operator} :{name}" for column, operator, name, _ in predicates)
    parameters = {name: value for _, _, name, value in predicates}
    rows = await conn.execute(text(f"""
        SELECT a.*, s.login FROM staff_audit a
        LEFT JOIN staff_accounts s ON s.id::text = a.actor
        WHERE {where or 'true'}
        ORDER BY a.id DESC LIMIT :limit OFFSET :offset
    """), dict(parameters, limit=limit, offset=offset))
    return rows.mappings().all()


if __name__ == "__main__":
    import argparse

    parser = argparse.ArgumentParser()
    parser.add_argument("--recover", action="store_true")
    asyncio.run(bootstrap(recover=parser.parse_args().recover))

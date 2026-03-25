"""FastAPI authentication dependencies for token-based auth."""

from fastapi import Depends, Header, HTTPException

from . import database as db


async def get_current_user(authorization: str = Header(None)) -> dict:
    """Require a valid Bearer token. Returns the user dict or raises 401."""
    if not authorization or not authorization.startswith("Bearer "):
        raise HTTPException(status_code=401, detail="Missing or invalid Authorization header")
    token = authorization[len("Bearer "):]
    user = db.get_user_by_token(token)
    if not user:
        raise HTTPException(status_code=401, detail="Invalid token")
    db.update_last_login(user["id"])
    return user


async def require_admin(user: dict = Depends(get_current_user)) -> dict:
    """Require the current user to be an admin. Raises 403 otherwise."""
    if user["role"] != "admin":
        raise HTTPException(status_code=403, detail="Admin access required")
    return user


async def optional_user(authorization: str = Header(None)) -> dict | None:
    """Return the user if a valid token is provided, None otherwise."""
    if not authorization or not authorization.startswith("Bearer "):
        return None
    token = authorization[len("Bearer "):]
    user = db.get_user_by_token(token)
    if user:
        db.update_last_login(user["id"])
    return user

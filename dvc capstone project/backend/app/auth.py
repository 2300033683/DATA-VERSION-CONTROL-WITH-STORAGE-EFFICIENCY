"""
Verifies the Supabase Auth access token sent by the frontend and extracts
the authenticated user's id.

Supports both Supabase signing modes:
- ES256 / RS256 through the project's JWKS endpoint.
- HS256 for legacy projects with SUPABASE_JWT_SECRET configured.
"""
import jwt
from fastapi import Header, HTTPException

from .config import SUPABASE_JWT_SECRET, SUPABASE_JWKS_URL

_jwks_client = jwt.PyJWKClient(SUPABASE_JWKS_URL, cache_keys=True)


def get_current_user_id(authorization: str = Header(None)) -> str:
    if not authorization or not authorization.startswith("Bearer "):
        raise HTTPException(
            status_code=401,
            detail="Missing or invalid Authorization header",
        )

    token = authorization.split(" ", 1)[1]

    try:
        header = jwt.get_unverified_header(token)
    except jwt.PyJWTError as exc:
        raise HTTPException(
            status_code=401,
            detail=f"Malformed token: {exc}",
        ) from exc

    algorithm = header.get("alg")

    try:
        if algorithm == "HS256":
            if not SUPABASE_JWT_SECRET:
                raise HTTPException(
                    status_code=401,
                    detail=(
                        "Token is HS256 but SUPABASE_JWT_SECRET is not "
                        "configured on the backend"
                    ),
                )

            payload = jwt.decode(
                token,
                SUPABASE_JWT_SECRET,
                algorithms=["HS256"],
                audience="authenticated",
            )
        else:
            signing_key = _jwks_client.get_signing_key_from_jwt(token)
            payload = jwt.decode(
                token,
                signing_key.key,
                algorithms=["ES256", "RS256"],
                audience="authenticated",
            )
    except jwt.PyJWTError as exc:
        raise HTTPException(
            status_code=401,
            detail=f"Invalid or expired token: {exc}",
        ) from exc

    user_id = payload.get("sub")
    if not isinstance(user_id, str) or not user_id:
        raise HTTPException(
            status_code=401,
            detail="Token is missing a valid user id claim",
        )

    return user_id
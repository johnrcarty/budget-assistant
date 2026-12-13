"""Per-user credentials for MCP, separate from app sessions and HA tokens."""
import hashlib
import re
import secrets
from datetime import datetime, timedelta, timezone
from typing import Annotated, Literal, TypedDict

from fastapi import Depends, FastAPI, HTTPException, Path, Request, Response
from pydantic import BaseModel, Field, StringConstraints

from .database import connect


_TOKEN_URL = '/api/integrations/mcp-tokens'
_TOKEN_PREFIX = 'ba_mcp_'
_TOKEN_PATTERN = re.compile(_TOKEN_PREFIX + r'[A-Za-z0-9_-]{43}')
_PUBLIC_COLUMNS = 'id, label, scope, access, created_at, expires_at'
Scope = Literal['household', 'personal']
Access = Literal['read', 'write']


class MCPIdentity(TypedDict):
    user_id: int
    household_id: int
    scope: Scope
    access: Access


class TokenCreate(BaseModel):
    label: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=100)]
    scope: Scope
    access: Access = 'read'
    expires_in_days: int = Field(default=90, strict=True, ge=1, le=365)


def _require_manage_header(request: Request) -> None:
    # A browser cannot send this header cross-origin without a CORS preflight.
    # Don't derive allowed origins from the internal host behind HA ingress.
    if request.headers.getlist('X-Budget-MCP-Manage') != ['1']:
        raise HTTPException(403, 'X-Budget-MCP-Manage: 1 is required')


def _token_hash(token: str) -> str:
    return hashlib.sha256(token.encode('ascii')).hexdigest()


def authenticate_mcp(request: Request) -> MCPIdentity:
    """Resolve an MCP bearer grant. Write grants also allow reading their scope."""
    invalid = HTTPException(401, 'A valid MCP bearer token is required', headers={'WWW-Authenticate': 'Bearer'})
    authorization = request.headers.getlist('Authorization')
    if len(authorization) != 1:
        raise invalid
    scheme, _, token = authorization[0].partition(' ')
    if scheme.lower() != 'bearer' or not _TOKEN_PATTERN.fullmatch(token):
        raise invalid
    with connect(request.app.state.db_path) as db:
        row = db.execute('''SELECT t.user_id, t.household_id, t.scope, t.access, t.expires_at
                            FROM mcp_tokens t JOIN users u ON u.id=t.user_id AND u.household_id=t.household_id
                            WHERE t.token_hash=?''', (_token_hash(token),)).fetchone()
    if row is None or datetime.fromisoformat(row['expires_at']) <= datetime.now(timezone.utc):
        raise invalid
    return {'user_id': row['user_id'], 'household_id': row['household_id'],
            'scope': row['scope'], 'access': row['access']}


def register_token_routes(app: FastAPI, current_user) -> None:
    """Register management routes using only the normal app auth dependency."""
    @app.post(_TOKEN_URL, status_code=201)
    def create_token(payload: TokenCreate, request: Request, response: Response, user=Depends(current_user)):
        _require_manage_header(request)
        token = _TOKEN_PREFIX + secrets.token_urlsafe(32)
        now = datetime.now(timezone.utc)
        metadata = {'label': payload.label, 'scope': payload.scope, 'access': payload.access,
                    'created_at': now.isoformat(),
                    'expires_at': (now + timedelta(days=payload.expires_in_days)).isoformat()}
        with connect(request.app.state.db_path) as db:
            token_id = db.execute('''INSERT INTO mcp_tokens
                (user_id, household_id, token_hash, label, scope, access, created_at, expires_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)''',
                (user['id'], user['household_id'], _token_hash(token),
                 metadata['label'], metadata['scope'], metadata['access'], metadata['created_at'],
                 metadata['expires_at'])).lastrowid
        response.headers['Cache-Control'] = 'no-store'
        return {'id': token_id, **metadata, 'token': token}

    @app.get(_TOKEN_URL)
    def list_tokens(request: Request, user=Depends(current_user)):
        with connect(request.app.state.db_path) as db:
            return [dict(row) for row in db.execute(f'''SELECT {_PUBLIC_COLUMNS} FROM mcp_tokens
                     WHERE user_id=? AND household_id=? ORDER BY id DESC''', (user['id'], user['household_id']))]

    @app.delete(_TOKEN_URL + '/{token_id}', status_code=204)
    def revoke_token(token_id: Annotated[int, Path(ge=1, le=2**63 - 1)], request: Request, user=Depends(current_user)):
        _require_manage_header(request)
        with connect(request.app.state.db_path) as db:
            removed = db.execute('DELETE FROM mcp_tokens WHERE id=? AND user_id=? AND household_id=?',
                                 (token_id, user['id'], user['household_id'])).rowcount
        if not removed:
            raise HTTPException(404, 'MCP token not found')
        return Response(status_code=204)

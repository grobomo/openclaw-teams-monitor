"""MS Graph Token Management — local mode.

Reads/refreshes tokens from ~/.msgraph/tokens.json.
Auto-refresh: 5 min before expiry with retry/backoff.
"""

import json
import logging
import os
import time
import requests
from pathlib import Path
from typing import Optional

log = logging.getLogger(__name__)

from .client import GraphClient, RetryConfig

# Override via environment or config
# Falls back to msgraph-lib constants if env vars not set
def _resolve_graph_config():
    """Resolve tenant/client IDs from env vars or shared msgraph-lib."""
    tenant = os.environ.get('MSGRAPH_TENANT_ID', '')
    client = os.environ.get('MSGRAPH_CLIENT_ID', '')
    if tenant and client:
        return tenant, client
    # Try importing from shared msgraph-lib
    try:
        import sys
        lib_path = str(Path.home() / 'Documents' / 'ProjectsCL1' / '_tmemu' / 'msgraph-lib')
        if lib_path not in sys.path:
            sys.path.insert(0, lib_path)
        import token_manager as _tm
        tenant = tenant or getattr(_tm, 'TENANT_ID', '')
        client = client or getattr(_tm, 'CLIENT_ID', '')
    except ImportError:
        pass
    return tenant, client

TENANT_ID, CLIENT_ID = _resolve_graph_config()
SCOPES = 'Mail.Read Mail.ReadWrite Mail.Send Chat.Read Chat.ReadWrite Calendars.ReadWrite User.Read offline_access'

DEFAULT_TOKEN_FILE = str(Path.home() / '.msgraph' / 'tokens.json')
REFRESH_BUFFER_SECONDS = 300  # refresh 5 min before expiry
REFRESH_MAX_RETRIES = 3
REFRESH_BASE_DELAY = 2  # seconds, doubles each retry


class TokenManager:
    """Local token manager for MS Graph API."""

    def __init__(
        self,
        token_file: Optional[str] = None,
        tenant_id: str = TENANT_ID,
        client_id: str = CLIENT_ID,
        **kwargs,  # accept and ignore legacy kwargs (mode, refresh_token_file)
    ):
        self.token_file = token_file or DEFAULT_TOKEN_FILE
        self.tenant_id = tenant_id
        self.client_id = client_id
        self._tokens: Optional[dict] = None

    def _load_tokens(self) -> dict:
        """Load tokens from JSON file (local mode)."""
        try:
            with open(self.token_file) as f:
                self._tokens = json.load(f)
                return self._tokens
        except (FileNotFoundError, json.JSONDecodeError):
            self._tokens = {}
            return self._tokens

    def _save_tokens(self, data: dict) -> None:
        """Save tokens to JSON file (local mode)."""
        os.makedirs(os.path.dirname(self.token_file), exist_ok=True)
        data['stored_at'] = time.strftime('%Y-%m-%dT%H:%M:%S')
        with open(self.token_file, 'w') as f:
            json.dump(data, f)
        try:
            os.chmod(self.token_file, 0o600)
        except OSError:
            pass
        self._tokens = data

    def _is_expired(self) -> bool:
        """Check if current token is expired or close to expiry."""
        tokens = self._tokens or self._load_tokens()
        stored_at = tokens.get('stored_at', '')
        expires_in = tokens.get('expires_in', 3600)
        if not stored_at:
            return True
        try:
            stored_time = time.mktime(time.strptime(stored_at, '%Y-%m-%dT%H:%M:%S'))
            return time.time() > (stored_time + expires_in - REFRESH_BUFFER_SECONDS)
        except (ValueError, OverflowError):
            return True

    def _load_refresh_token(self) -> Optional[str]:
        """Load refresh token from tokens cache."""
        tokens = self._tokens or self._load_tokens()
        return tokens.get('refresh_token')

    def _refresh(self) -> Optional[str]:
        """Refresh the access token using the refresh token.

        Retries up to REFRESH_MAX_RETRIES times with exponential backoff
        on transient errors (network, 5xx, 429).
        """
        rt = self._load_refresh_token()
        if not rt:
            return None

        last_err = None
        for attempt in range(REFRESH_MAX_RETRIES):
            try:
                r = requests.post(
                    f'https://login.microsoftonline.com/{self.tenant_id}/oauth2/v2.0/token',
                    data={
                        'grant_type': 'refresh_token',
                        'client_id': self.client_id,
                        'refresh_token': rt,
                        'scope': SCOPES,
                    },
                    timeout=30,
                )
                if r.status_code == 200:
                    resp = r.json()
                    access_token = resp['access_token']
                    new_rt = resp.get('refresh_token', rt)
                    expires_in = resp.get('expires_in', 3600)

                    self._save_tokens({
                        'access_token': access_token,
                        'refresh_token': new_rt,
                        'expires_in': expires_in,
                    })

                    if attempt > 0:
                        log.info('Token refresh succeeded on attempt %d', attempt + 1)
                    return access_token

                # Non-retryable client errors (400, 401, 403) — bad token, stop immediately
                if 400 <= r.status_code < 500 and r.status_code != 429:
                    log.error('Token refresh failed (HTTP %d): %s', r.status_code, r.text[:200])
                    return None

                # Retryable: 429 or 5xx
                last_err = f'HTTP {r.status_code}'
                log.warning('Token refresh attempt %d/%d failed (%s), retrying...',
                            attempt + 1, REFRESH_MAX_RETRIES, last_err)

            except (requests.ConnectionError, requests.Timeout) as e:
                last_err = str(e)
                log.warning('Token refresh attempt %d/%d failed (%s), retrying...',
                            attempt + 1, REFRESH_MAX_RETRIES, type(e).__name__)
            except Exception as e:
                log.error('Token refresh unexpected error: %s', e)
                return None

            # Exponential backoff: 2s, 4s, 8s...
            if attempt < REFRESH_MAX_RETRIES - 1:
                delay = REFRESH_BASE_DELAY * (2 ** attempt)
                time.sleep(delay)

        log.error('Token refresh failed after %d attempts (last: %s)', REFRESH_MAX_RETRIES, last_err)
        return None

    def get_token(self) -> Optional[str]:
        """Get a valid access token, refreshing if needed."""
        tokens = self._load_tokens()
        if tokens.get('access_token') and not self._is_expired():
            return tokens['access_token']
        return self._refresh()

    def get_client(self, **kwargs) -> GraphClient:
        """Get a GraphClient with a valid token."""
        token = self.get_token()
        if not token:
            raise RuntimeError('No valid Graph token. Run token_manager.py to authenticate.')
        return GraphClient(token=token, **kwargs)


def get_token(
    token_file: Optional[str] = None,
    **kwargs,
) -> Optional[str]:
    """Convenience function: get a valid access token."""
    tm = TokenManager(token_file=token_file, **kwargs)
    return tm.get_token()

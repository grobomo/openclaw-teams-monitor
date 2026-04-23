"""MS Graph API Client — Python port of Fu's msgraph-api-typescript-library patterns.

Layer 1: HTTP client with retry, structured errors, and configurable base URL.
Mirrors: src/client.ts, apis/msgraph/v1/_retry.ts, apis/msgraph/v1/_errors.ts
"""

import time
import requests
from dataclasses import dataclass, field
from typing import Any, Optional


# ── Retry Configuration ─────────────────────────────────────────────

IDEMPOTENT_METHODS = frozenset(['GET', 'HEAD', 'OPTIONS'])
DEFAULT_RETRYABLE_STATUSES = [429, 502, 503, 504]


@dataclass
class RetryConfig:
    """Retry configuration matching Fu's RetryConfig interface."""
    max_retries: int = 3
    initial_delay_ms: int = 1000
    backoff_multiplier: float = 2.0
    max_retry_after_ms: int = 30000
    retryable_statuses: list = field(default_factory=lambda: list(DEFAULT_RETRYABLE_STATUSES))
    retry_mutations: bool = False


def parse_retry_after(value: Optional[str]) -> Optional[int]:
    """Parse Retry-After header to milliseconds. Supports seconds and HTTP-date formats."""
    if not value:
        return None
    try:
        seconds = int(value)
        if seconds >= 0:
            return seconds * 1000
    except (ValueError, TypeError):
        pass
    # HTTP-date format
    try:
        from email.utils import parsedate_to_datetime
        dt = parsedate_to_datetime(value)
        delay_ms = int((dt.timestamp() - time.time()) * 1000)
        return max(delay_ms, 0)
    except Exception:
        pass
    return None


# ── Error Types ──────────────────────────────────────────────────────

class GraphHttpError(Exception):
    """HTTP error from MS Graph API. Mirrors Fu's MSGraphHttpError."""

    def __init__(self, status_code: int, body: Any, headers: Optional[dict] = None):
        self.status_code = status_code
        self.body = body
        self.headers = headers or {}
        message = _extract_error_message(body)
        super().__init__(f"MS Graph API Error {status_code}: {message}")

    def get_error_code(self) -> str:
        if isinstance(self.body, dict):
            error = self.body.get('error', {})
            if isinstance(error, dict):
                return error.get('code', 'UnknownError')
        return 'UnknownError'

    def get_detailed_message(self) -> str:
        return _extract_error_message(self.body)


def _extract_error_message(body: Any) -> str:
    if not body:
        return 'Unknown error occurred'
    if isinstance(body, dict):
        error = body.get('error', {})
        if isinstance(error, dict) and error.get('message'):
            return error['message']
        if body.get('message'):
            return body['message']
    if isinstance(body, str):
        return body
    return 'Unknown error occurred'


# ── Recovery Hints ───────────────────────────────────────────────────

_GRAPH_CODE_HINTS = {
    'InvalidAuthenticationToken': 'Token expired. Refresh the OAuth access token and retry.',
    'AuthenticationError': 'Authentication failed. Re-authenticate with get_token().',
    'ExpiredToken': 'Token has expired. Call get_token() to refresh.',
    'TokenNotFound': 'No token provided. Authenticate first.',
    'Authorization_RequestDenied': 'Missing required permissions. Check OAuth scopes.',
    'Forbidden': 'Access denied. Check account privileges.',
    'AccessDenied': 'Access denied. Verify application permissions in Azure AD.',
    'ResourceNotFound': 'Resource not found. Verify the resource ID or path.',
    'ItemNotFound': 'Item does not exist. Check ID and deletion status.',
    'MailboxNotFound': 'Mailbox not found. Verify Exchange Online license.',
    'Request_BadRequest': 'Invalid request format. Check parameters and body.',
    'InvalidRequest': 'Malformed request. Verify URL and body structure.',
    'TooManyRequests': 'Rate limit exceeded. Retry after Retry-After period.',
    'ApplicationThrottled': 'Application throttled. Reduce request frequency.',
    'ServiceNotAvailable': 'Graph service temporarily unavailable. Retry with backoff.',
    'GeneralException': 'Unexpected error. Retry or contact support.',
    'UnknownError': 'Unknown error. Check details and retry.',
}

_STATUS_HINTS = {
    400: 'Bad request. Check query parameters and request body.',
    401: 'Authentication required. Refresh token and retry.',
    403: 'Forbidden. Check OAuth scopes and permissions.',
    404: 'Resource not found. Verify the resource ID or path.',
    409: 'Conflict. Resource may have been modified. Refresh and retry.',
    429: 'Rate limited. Wait for Retry-After duration, then retry.',
    500: 'Internal server error. Retry the request.',
    502: 'Bad gateway. Temporary issue. Retry after brief delay.',
    503: 'Service unavailable. Retry with exponential backoff.',
    504: 'Gateway timeout. Retry with simpler query.',
}


def parse_error(error: GraphHttpError) -> dict:
    """Parse a GraphHttpError into a structured dict with recovery hints.
    Mirrors Fu's parseError() function."""
    code = error.get_error_code()
    message = error.get_detailed_message()

    details = {}
    if isinstance(error.body, dict):
        inner = error.body.get('error', {})
        if isinstance(inner, dict):
            inner_error = inner.get('innerError', {})
            if isinstance(inner_error, dict):
                if inner_error.get('request-id'):
                    details['request_id'] = inner_error['request-id']
                if inner_error.get('date'):
                    details['date'] = inner_error['date']

    hint = _GRAPH_CODE_HINTS.get(code)
    if not hint:
        hint = _STATUS_HINTS.get(error.status_code)
    if not hint:
        if error.status_code >= 500:
            hint = 'Server error. Retry with exponential backoff.'
        elif error.status_code >= 400:
            hint = 'Client error. Review request parameters and authentication.'
        else:
            hint = 'Unexpected error. Check details and retry.'

    result = {
        'status_code': error.status_code,
        'code': code,
        'message': message,
        'recovery_hint': hint,
    }
    if details:
        result['details'] = details
    return result


# ── GraphClient ──────────────────────────────────────────────────────

class GraphClient:
    """MS Graph API HTTP client with retry, timeout, and structured errors.

    Mirrors Fu's modular API client pattern:
    - Configurable base URL and timeout
    - Exponential backoff retry for 429/5xx (GET only by default)
    - Retry-After header support
    - Structured error types with recovery hints
    """

    def __init__(
        self,
        token: str,
        base_url: str = 'https://graph.microsoft.com/v1.0',
        timeout: int = 30,
        retry: Optional[RetryConfig] = None,
    ):
        self.token = token
        self.base_url = base_url.rstrip('/')
        self.timeout = timeout
        self.retry = retry or RetryConfig()

    def _headers(self) -> dict:
        return {
            'Authorization': f'Bearer {self.token}',
            'Content-Type': 'application/json',
        }

    def _build_url(self, path: str) -> str:
        if path.startswith('http'):
            return path
        sep = '' if path.startswith('/') else '/'
        return f'{self.base_url}{sep}{path}'

    def _do_request(self, method: str, url: str, **kwargs) -> requests.Response:
        """Execute a single HTTP request. Override this for testing."""
        return requests.request(method, url, headers=self._headers(), timeout=self.timeout, **kwargs)

    def _request(self, method: str, path: str, **kwargs) -> Any:
        """Execute request with retry logic."""
        url = self._build_url(path)
        cfg = self.retry
        method_upper = method.upper()

        # Don't retry mutations unless explicitly opted in
        if not cfg.retry_mutations and method_upper not in IDEMPOTENT_METHODS:
            resp = self._do_request(method, url, **kwargs)
            if resp.status_code >= 400:
                raise GraphHttpError(resp.status_code, _try_parse_json(resp), dict(resp.headers))
            return resp.json() if resp.content else None

        last_error = None
        for attempt in range(cfg.max_retries + 1):
            try:
                resp = self._do_request(method, url, **kwargs)
                if resp.status_code >= 400:
                    raise GraphHttpError(resp.status_code, _try_parse_json(resp), dict(resp.headers))
                return resp.json() if resp.content else None
            except GraphHttpError as e:
                last_error = e
                if e.status_code not in cfg.retryable_statuses:
                    raise
                if attempt == cfg.max_retries:
                    raise

                # Determine delay
                retry_after_ms = parse_retry_after(e.headers.get('Retry-After'))
                if retry_after_ms is not None:
                    if retry_after_ms > cfg.max_retry_after_ms:
                        raise GraphHttpError(
                            e.status_code,
                            {'error': {'code': 'TooManyRequests',
                                       'message': f'Rate limit lockout: server requested {retry_after_ms}ms, '
                                                   f'exceeds max {cfg.max_retry_after_ms}ms'}},
                            e.headers,
                        )
                    delay_s = retry_after_ms / 1000.0
                else:
                    delay_s = (cfg.initial_delay_ms * (cfg.backoff_multiplier ** attempt)) / 1000.0

                time.sleep(delay_s)

        raise last_error  # pragma: no cover

    def get(self, path: str, params: Optional[dict] = None) -> Any:
        return self._request('GET', path, params=params)

    def post(self, path: str, body: Any = None) -> Any:
        return self._request('POST', path, json=body)

    def patch(self, path: str, body: Any = None) -> Any:
        return self._request('PATCH', path, json=body)

    def delete(self, path: str) -> Any:
        return self._request('DELETE', path)


def _try_parse_json(resp: requests.Response) -> Any:
    try:
        return resp.json()
    except Exception:
        return {'error': {'code': 'UnknownError', 'message': resp.text or 'Unknown error'}}

"""Small synchronous REST client for the versioned integrated runtime API.

The host supplies the authenticated base URL and bearer token. This client
does not discover hosts, persist credentials, retry writes, or call MCP.
"""
import json
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
from urllib.request import Request, urlopen
from .http_contract import OPERATION_ID_PATTERN, PROJECT_ID_PATTERN


MAX_REQUEST_BYTES = 32768
MAX_RESPONSE_BYTES = 16 * 1024 * 1024
_PROJECT = PROJECT_ID_PATTERN
_OPERATION = OPERATION_ID_PATTERN


class WorkbenchClientError(Exception):
    """Safe client error; never includes the bearer token or response body."""

    def __init__(self, message, *, status=None, code=None):
        super().__init__(message)
        self.status = status
        self.code = code


class WorkbenchClient:
    def __init__(self, base_url, token, *, timeout=15):
        if not isinstance(base_url, str):
            raise ValueError("An explicit API base URL is required")
        parsed = urlsplit(base_url)
        if (parsed.scheme not in ("http", "https") or not parsed.hostname or
                parsed.username is not None or parsed.password is not None or
                parsed.path not in ("", "/") or parsed.query or parsed.fragment):
            raise ValueError("Invalid API base URL")
        if parsed.scheme == "http" and parsed.hostname not in ("localhost", "127.0.0.1", "::1"):
            raise ValueError("HTTP is restricted to loopback; remote APIs require HTTPS")
        if (not isinstance(token, str) or not token.isascii() or not 32 <= len(token) <= 512 or
                any(ch.isspace() for ch in token)):
            raise ValueError("Invalid host-supplied bearer token")
        if type(timeout) not in (int, float) or not 0 < timeout <= 120:
            raise ValueError("Invalid request timeout")
        self.base_url = base_url.rstrip("/")
        self._token = token
        self.timeout = timeout

    def call(self, project, operation, payload):
        if not isinstance(project, str) or not _PROJECT.fullmatch(project):
            raise ValueError("Invalid project identifier")
        if not isinstance(operation, str) or not _OPERATION.fullmatch(operation):
            raise ValueError("Invalid operation identifier")
        if not isinstance(payload, dict):
            raise ValueError("Operation payload must be a JSON object")
        try:
            body = json.dumps(payload, ensure_ascii=False, allow_nan=False, separators=(",", ":")).encode("utf-8")
        except (TypeError, ValueError, UnicodeError) as error:
            raise ValueError("Operation payload is not valid JSON") from error
        if not 1 <= len(body) <= MAX_REQUEST_BYTES:
            raise ValueError("Operation payload exceeds the REST request budget")
        url = f"{self.base_url}/v1/projects/{project}/operations/{operation}"
        request = Request(url, data=body, method="POST", headers={
            "Authorization": "Bearer " + self._token,
            "Content-Type": "application/json",
            "Accept": "application/json",
        })
        try:
            with urlopen(request, timeout=self.timeout) as response:
                data = response.read(MAX_RESPONSE_BYTES + 1)
                if len(data) > MAX_RESPONSE_BYTES:
                    raise WorkbenchClientError("API response exceeds the client budget")
                return self._decode(data)
        except HTTPError as error:
            try:
                data = error.read(4096)
            finally:
                error.close()
            try:
                payload = json.loads(data)
                code = payload.get("error") if isinstance(payload, dict) else None
            except (ValueError, UnicodeError):
                code = None
            raise WorkbenchClientError("API request was rejected", status=error.code,
                                       code=code if isinstance(code, str) else None) from None
        except URLError as error:
            raise WorkbenchClientError("API transport failed") from None

    @staticmethod
    def _decode(data):
        def unique_pairs(pairs):
            result = {}
            for key, value in pairs:
                if key in result:
                    raise ValueError("duplicate JSON key")
                result[key] = value
            return result

        def reject_constant(value):
            raise ValueError("nonfinite JSON constant")

        try:
            result = json.loads(data, object_pairs_hook=unique_pairs, parse_constant=reject_constant)
        except (ValueError, UnicodeError) as error:
            raise WorkbenchClientError("API returned invalid JSON") from error
        if not isinstance(result, dict):
            raise WorkbenchClientError("API response must be a JSON object")
        return result

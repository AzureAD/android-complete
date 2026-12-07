# Copyright (c) Microsoft Corporation. All rights reserved.
# Licensed under the MIT License.
"""
Entra ID JWT validation middleware for the MCP server.

Validates Bearer tokens using Entra ID's OIDC discovery and JWKS public keys.
No client secret required — uses public key validation only.

Environment variables:
    AUTH_ENABLED        – "true" to enable (default: "false")
    AUTH_TENANT_ID      – Azure AD tenant ID (default: Microsoft tenant)
    AUTH_CLIENT_ID      – App registration client (audience) ID
    AUTH_ALLOWED_APP_IDS – Comma-separated list of allowed client app IDs (azp claim)
"""

import asyncio
import functools
import json
import os
import threading
import logging
from typing import Any

from starlette.responses import JSONResponse

from android_dri_mcp_server.user_context import UserContext, set_user_context, reset_user_context

logger = logging.getLogger("android_dri_mcp_server.auth")

# Defaults
_DEFAULT_TENANT = "72f988bf-86f1-41af-91ab-2d7cd011db47"


class AuthError(Exception):
    """
    Raised when token validation fails.

    Carries the optional ``WWW-Authenticate`` header value that MISE produced so
    the middleware can surface an RFC 6750 / RFC 9728 compliant 401 response.
    """

    def __init__(self, message: str, www_authenticate: str | None = None) -> None:
        super().__init__(message)
        self.www_authenticate = www_authenticate


class _MiseValidator:
    """
    Thin wrapper around the MISE Adapter for Python (the in-process native
    validator).

    MISE performs signature / issuer / audience / tenant validation according to
    the supplied ``appsettings`` config, and — critically — emits compliant
    ``MISE_AUTHN`` key-discovery telemetry to eSTS, which is what the MISE
    Compliance KPI requires. (This replaces the previous hand-rolled PyJWT
    validation that spoofed ``MISE_Python`` key-discovery headers, which the KPI
    pipeline classifies as "Unknown" and drops.)

    The ``mise`` package is imported **lazily** so importing this module does not
    require the native library or the IDDP-feed package to be present (e.g. for
    local development / unit tests where auth is disabled).
    """

    def __init__(
        self,
        tenant_id: str,
        client_id: str,
        valid_tenant_ids: set[str] | None,
    ) -> None:
        self._tenant_id = tenant_id
        self._client_id = client_id
        self._valid_tenant_ids = valid_tenant_ids or {tenant_id}
        self._client = None  # mise.Mise instance, created on first configure()
        self._lock = threading.Lock()

    def _build_config(self) -> str:
        """Build the MISE ``appsettings`` JSON (documented MISE v2.0 native shape).

        The exact shape below was validated end-to-end against a real Entra v2.0
        bearer access token. Two non-obvious requirements (confirmed via the MISE
        native log callback) make the difference between a working validator and
        every token 401ing:

        * The inbound token type is ``AccessToken`` (not ``Jwt``); it must be
          declared under ``AzureAd.Protocols.Bearer.TokenTypes``. Without it MISE
          reports "No policy found for token type: AccessToken" (or, with no
          Protocols block, "authentication result is not set on the context").
        * ``AllowMissingIdTypeClaim`` must be set **inside the AccessToken token
          type** — Entra corp/PPE user tokens routinely omit ``idtyp``, and setting
          it only at the AzureAd level is NOT honored by the native adapter (MISE
          returns "The 'idtyp' claim is required").
        """
        return json.dumps(
            {
                "MiseVersion": "2.0",
                "AzureAd": {
                    "Instance": "https://login.microsoftonline.com/",
                    "ClientId": self._client_id,
                    "TenantId": self._tenant_id,
                    "ValidTenantIds": sorted(self._valid_tenant_ids),
                    "Audiences": [self._client_id, f"api://{self._client_id}"],
                    "AllowMissingIdTypeClaim": True,
                    "ShowPII": False,
                    "Logging": {"LogLevel": "Warning"},
                    "Modules": {},
                    "Protocols": {
                        "Bearer": {
                            "TokenTypes": {
                                "AccessToken": {
                                    "UserToken": True,
                                    "AppToken": True,
                                    # REQUIRED here (not just at AzureAd level) —
                                    # corp/PPE user tokens omit the idtyp claim.
                                    "AllowMissingIdTypeClaim": True,
                                }
                            }
                        }
                    },
                },
                # TrV2 is the MISE v2.0 token-validation (AuthN) module — required or
                # MISE produces no authentication result. Authorization is left to
                # this app (azp/role checks in validate_token()).
                "Mise": {
                    "TrV2": {"Enabled": True},
                },
            }
        )

    def ensure_configured(self) -> None:
        """Import and configure the native MISE client exactly once (thread-safe)."""
        if self._client is not None:
            return
        with self._lock:
            if self._client is not None:
                return
            import mise  # lazy: needs native lib + IDDP-feed package (Docker layer)

            client = mise.Mise()
            # NOTE: the section name is case-sensitive and MUST match the JSON key
            # exactly ("AzureAd"). Passing "AzureAD" makes MISE read an empty
            # section → no modules/audience → validate() fails with
            # "Mise authentication result is not set on the context".
            result = client.configure(self._build_config(), "AzureAd")
            if result.error_code != 0:
                raise RuntimeError(
                    f"MISE configure failed (code {result.error_code}): "
                    f"{result.error_description}"
                )
            self._client = client
            logger.info("MISE validator configured (audience=%s)", self._client_id)

    def warmup(self) -> None:
        """
        Configure MISE and exercise the native validate path once at startup.

        This forces native library load + globalization (ICU) init to happen at
        boot — so a misconfigured container (e.g. missing OS ICU package) fails
        fast on start rather than on the first authenticated request. The
        throwaway token is expected to fail validation; we only care that the
        native path executed.
        """
        self.ensure_configured()
        try:
            import mise

            vin = mise.MiseValidationInput()
            vin.authorization_header = "Bearer warmup"
            vin.original_uri_header = "https://localhost/"
            vin.original_method_header = "GET"
            self._client.validate(vin)
        except Exception:
            logger.debug("MISE warmup validate (throwaway) completed")

    def validate(self, authorization_header: str, url: str, method: str) -> dict[str, Any]:
        """
        Validate an inbound bearer token via MISE.

        Returns a flattened claims dict on success. Raises :class:`AuthError`
        (carrying MISE's ``WWW-Authenticate`` header) on any validation failure.
        """
        import mise  # lazy

        self.ensure_configured()

        vin = mise.MiseValidationInput()
        vin.authorization_header = authorization_header
        vin.original_uri_header = url
        vin.original_method_header = method

        result = self._client.validate(vin)
        status = result.http_response_status_code
        if status != 200:
            raise AuthError(
                result.error_description or f"MISE validation failed (HTTP {status})",
                www_authenticate=result.www_authenticate,
            )
        return _claims_to_dict(result.subject_claims)


def _claims_to_dict(subject_claims: list) -> dict[str, Any]:
    """
    Flatten MISE subject claims (name/value pairs) into a dict.

    Multi-valued claims (e.g. ``roles``, ``groups``, ``wids``) are collapsed into
    a list; single-valued claims map to a scalar value.
    """
    claims: dict[str, Any] = {}
    for c in subject_claims:
        name, value = c.name, c.value
        if name in claims:
            existing = claims[name]
            if isinstance(existing, list):
                existing.append(value)
            else:
                claims[name] = [existing, value]
        else:
            claims[name] = value
    return claims


# Module-level singleton validator (configured lazily from env-derived settings).
_validator: _MiseValidator | None = None


def _get_validator(
    tenant_id: str,
    client_id: str,
    valid_tenant_ids: set[str] | None,
) -> _MiseValidator:
    global _validator
    if _validator is None:
        _validator = _MiseValidator(tenant_id, client_id, valid_tenant_ids)
    return _validator


def validate_token(
    authorization_header: str,
    tenant_id: str,
    client_id: str,
    allowed_app_ids: set[str] | None,
    required_roles: set[str] | None = None,
    *,
    url: str = "",
    method: str = "GET",
    valid_tenant_ids: set[str] | None = None,
    allowed_group_ids: set[str] | None = None,
) -> dict[str, Any]:
    """
    Validate a Bearer token using MISE. Returns the claims dict on success.
    Raises :class:`AuthError` on failure.

    MISE enforces signature, issuer, audience, and tenant (via ``ValidTenantIds``).
    The app-level checks below additionally enforce an ``azp`` allow-list and
    app-role membership.
    """
    validator = _get_validator(tenant_id, client_id, valid_tenant_ids)
    claims = validator.validate(authorization_header, url, method)

    # Verify calling application (azp for v2, appid for v1)
    if allowed_app_ids:
        caller = claims.get("azp") or claims.get("appid") or ""
        if caller not in allowed_app_ids:
            raise AuthError(f"Calling application {caller} is not in the allowed list")

    # Verify app role membership (roles claim populated by Entra when a user/group
    # is assigned an app role on the app registration)
    if required_roles:
        roles = claims.get("roles", [])
        token_roles = set(roles if isinstance(roles, list) else [roles])
        if not token_roles & required_roles:
            raise AuthError(
                f"User does not have any required role. "
                f"Has: {token_roles}, needs one of: {required_roles}"
            )

    if allowed_group_ids:
        groups = claims.get("groups", [])
        token_groups = set(groups if isinstance(groups, list) else [groups])
        if not token_groups & allowed_group_ids:
            raise AuthError("Token does not contain a required group membership")

    return claims


class EntraAuthMiddleware:
    """
    Pure ASGI middleware that enforces Entra ID Bearer token auth.

    Uses raw ASGI interface instead of BaseHTTPMiddleware to avoid
    breaking SSE / streaming responses (required by MCP streamable-http).

    Passes through health-check paths (/) and auth-metadata paths.
    Returns 401 for missing/invalid tokens.
    """

    def __init__(
        self,
        app: Any,
        tenant_id: str,
        client_id: str,
        allowed_app_ids: set[str] | None = None,
        required_roles: set[str] | None = None,
        valid_tenant_ids: set[str] | None = None,
        allowed_group_ids: set[str] | None = None,
    ) -> None:
        self.app = app
        self.tenant_id = tenant_id
        self.client_id = client_id
        self.allowed_app_ids = allowed_app_ids
        self.required_roles = required_roles
        self.valid_tenant_ids = valid_tenant_ids
        self.allowed_group_ids = allowed_group_ids
        # Warm up MISE at startup so the native library load + globalization (ICU)
        # init happen at boot (fail fast) rather than on the first authenticated
        # request, per the MISE Adapter for Python guidance.
        _get_validator(tenant_id, client_id, valid_tenant_ids).warmup()

    async def __call__(self, scope: dict, receive: Any, send: Any) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        path = scope["path"]
        method = scope.get("method", "?")

        # Allow health probes, OAuth metadata, and OAuth flow endpoints
        if path in ("/", "/health", "/ready") or path.startswith("/.well-known/") or path.startswith("/oauth/"):
            await self.app(scope, receive, send)
            return

        # Extract headers
        headers = {k.decode(): v.decode() for k, v in scope.get("headers", [])}
        host = headers.get("host", "")
        auth_header = headers.get("authorization", "")

        logger.info("Auth middleware: %s %s (has_token=%s)", method, path, auth_header.startswith("Bearer "))

        resource_metadata = f"https://{host}/.well-known/oauth-protected-resource"
        www_auth = f'Bearer resource_metadata="{resource_metadata}"'

        if not auth_header.startswith("Bearer "):
            # No token — reject with 401 and WWW-Authenticate pointing to
            # the OAuth protected resource metadata (RFC 9728).  This is
            # the same enforcement that Easy Auth provides for DRICopilot:
            # every request to /mcp must carry a valid Bearer token.
            logger.warning("Auth middleware: no Bearer token on %s %s — returning 401", method, path)
            response = JSONResponse(
                {"error": "Authentication required"},
                status_code=401,
                headers={"WWW-Authenticate": www_auth},
            )
            await response(scope, receive, send)
            return

        token = auth_header[7:]  # strip "Bearer " (raw token kept for OBO exchange)

        # Reconstruct the original request URI + HTTP method for the MISE
        # validation input (MISE consumes the full authorization header plus the
        # original URI/method).
        scheme = scope.get("scheme", "https")
        raw_path = scope.get("raw_path")
        path_str = raw_path.decode() if isinstance(raw_path, (bytes, bytearray)) else path
        query = scope.get("query_string", b"")
        query_str = query.decode() if isinstance(query, (bytes, bytearray)) else (query or "")
        url = f"{scheme}://{host}{path_str}" + (f"?{query_str}" if query_str else "")

        try:
            # MISE validate() is synchronous and native (CPU / JWKS-bound); run it
            # in a thread so it never blocks the asyncio event loop.
            loop = asyncio.get_running_loop()
            claims = await loop.run_in_executor(
                None,
                functools.partial(
                    validate_token,
                    auth_header,
                    self.tenant_id,
                    self.client_id,
                    self.allowed_app_ids,
                    self.required_roles,
                    url=url,
                    method=method,
                    valid_tenant_ids=self.valid_tenant_ids,
                    allowed_group_ids=self.allowed_group_ids,
                ),
            )
            logger.info("Auth middleware: token validated")
            # Store claims and raw token in scope state for downstream use
            scope.setdefault("state", {})["auth_claims"] = claims
            scope["state"]["auth_token"] = token  # raw Bearer token for OBO exchange

            # Set per-request user context (accessible via contextvars in tool functions)
            user_email = claims.get("preferred_username") or claims.get("upn") or ""
            user_ctx = UserContext(
                email=user_email,
                raw_token=token,
                claims=claims,
            )
            context_token = set_user_context(user_ctx)
        except AuthError as e:
            logger.warning("Token validation failed")
            response = JSONResponse(
                {"error": "Invalid token"},
                status_code=401,
                headers={"WWW-Authenticate": e.www_authenticate or www_auth},
            )
            await response(scope, receive, send)
            return
        except Exception as e:
            logger.error("Authentication error (%s)", type(e).__name__)
            response = JSONResponse({"error": "Authentication error"}, status_code=500)
            await response(scope, receive, send)
            return

        try:
            await self.app(scope, receive, send)
        finally:
            reset_user_context(context_token)


def build_auth_middleware_args() -> dict[str, Any] | None:
    """
    Read auth config from environment. Returns kwargs for EntraAuthMiddleware,
    or None if auth is disabled.
    """
    if os.environ.get("AUTH_ENABLED", "false").lower() != "true":
        return None

    tenant_id = os.environ.get("AUTH_TENANT_ID", _DEFAULT_TENANT)
    client_id = os.environ.get("AUTH_CLIENT_ID", "")
    if not client_id:
        raise ValueError("AUTH_ENABLED=true requires AUTH_CLIENT_ID")

    allowed_raw = os.environ.get("AUTH_ALLOWED_APP_IDS", "")
    allowed_app_ids = {a.strip() for a in allowed_raw.split(",") if a.strip()} if allowed_raw else None

    required_roles_raw = os.environ.get("AUTH_REQUIRED_ROLES", "")
    required_roles = {r.strip() for r in required_roles_raw.split(",") if r.strip()} if required_roles_raw else None
    groups_raw = os.environ.get("AUTH_ALLOWED_GROUP_IDS", "")
    allowed_group_ids = {g.strip() for g in groups_raw.split(",") if g.strip()} or None

    # Tenants MISE will accept tokens from (ValidTenantIds allow-list). Defaults to
    # the single AUTH_TENANT_ID; set AUTH_VALID_TENANT_IDS (comma-separated) for
    # multi-tenant, or "*" to accept any tenant.
    valid_tenants_raw = os.environ.get("AUTH_VALID_TENANT_IDS", "")
    valid_tenant_ids = (
        {t.strip() for t in valid_tenants_raw.split(",") if t.strip()}
        if valid_tenants_raw
        else {tenant_id}
    )

    logger.info(
        "Auth enabled: tenant=%s, audience=%s, valid_tenants=%s, allowed_apps=%s, required_roles=%s",
        tenant_id, client_id, valid_tenant_ids, allowed_app_ids or "any", required_roles or "any",
    )
    return {
        "tenant_id": tenant_id,
        "client_id": client_id,
        "allowed_app_ids": allowed_app_ids,
        "required_roles": required_roles,
        "valid_tenant_ids": valid_tenant_ids,
        "allowed_group_ids": allowed_group_ids,
    }

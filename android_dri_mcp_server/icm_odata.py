# Copyright (c) Microsoft Corporation. All rights reserved.
# Licensed under the MIT License.
"""
Lightweight ICM OData API client for the MCP server.

Two auth modes, selected by the ``ICM_USE_CERTIFICATE`` env var:

* Certificate mode (default, ``ICM_USE_CERTIFICATE`` unset/true) -- uses the
  ``/api/cert`` endpoint. The certificate ``DRICopilotOAuthCertificate`` is
  fetched from Azure Key Vault ``msalandroidamlkeyvault`` using Managed
  Identity, then presented as a TLS client certificate to the ICM OData API.
* Managed-identity mode (``ICM_USE_CERTIFICATE=false``) -- uses the
  ``/api/user`` endpoint with a Bearer token acquired for ``api://icmapi-prod``
  via the same Managed Identity. No client certificate is used for the ICM
  call in this mode.
"""

import base64
import logging
import os
import tempfile
import threading
from concurrent.futures import ThreadPoolExecutor, as_completed
from typing import Optional

import requests
from azure.identity import DefaultAzureCredential, ManagedIdentityCredential
from azure.keyvault.certificates import CertificateClient
from azure.keyvault.secrets import SecretClient
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.serialization import pkcs12

from android_dri_mcp_server.content_sanitizer import sanitize_discussion_entry
from android_dri_mcp_server.restricted_cri_checker import validate_incident_id

logger = logging.getLogger("android_dri_mcp_server.icm_odata")

_ICM_ENDPOINT = "https://prod.microsofticm.com"
_KEYVAULT_URI = "https://msalandroidamlkeyvault.vault.azure.net/"
_CERT_NAME = "DRICopilotOAuthCertificate"
# Token audience/scope for MSI-based /api/user auth.
_ICM_AUDIENCE = os.environ.get("ICM_TOKEN_SCOPE", "api://icmapi-prod")


def _use_certificate() -> bool:
    """True -> cert-based /api/cert; False -> MSI-based /api/user."""
    return os.environ.get("ICM_USE_CERTIFICATE", "true").strip().lower() not in ("false", "0", "no")

# Shared thread pool for parallel OData calls
_odata_pool = ThreadPoolExecutor(max_workers=3, thread_name_prefix="icm-odata")


class IcmODataClient:
    """Fetches live incident data from the ICM OData ``/api/cert`` endpoint."""

    def __init__(self):
        self._credential = None
        self._cert_pem_path: Optional[str] = None
        self._key_pem_path: Optional[str] = None
        self._session: Optional[requests.Session] = None
        self._cert_lock = threading.Lock()
        self._cert_directory: Optional[tempfile.TemporaryDirectory] = None
        self._use_cert = _use_certificate()
        self._api_prefix = "/api/cert" if self._use_cert else "/api/user"
        logger.info(
            "ICM OData auth mode: %s (%s)",
            "certificate" if self._use_cert else "managed-identity",
            self._api_prefix,
        )

    @property
    def credential(self):
        if self._credential is None:
            client_id = os.environ.get("AZURE_CLIENT_ID")
            if client_id:
                self._credential = ManagedIdentityCredential(client_id=client_id)
                logger.info("Using ManagedIdentityCredential (client_id=%s)", client_id)
            else:
                self._credential = DefaultAzureCredential(
                    additionally_allowed_tenants=["*"],
                    exclude_shared_token_cache_credential=True,
                )
                logger.info("Using DefaultAzureCredential")
        return self._credential

    def _ensure_cert(self) -> tuple[str, str]:
        """Download cert from Key Vault once and cache PEM paths."""
        with self._cert_lock:
            return self._download_cert()

    def _download_cert(self) -> tuple[str, str]:
        if self._cert_pem_path and self._key_pem_path:
            if os.path.exists(self._cert_pem_path) and os.path.exists(self._key_pem_path):
                return self._cert_pem_path, self._key_pem_path

        logger.info("Downloading certificate '%s' from Key Vault", _CERT_NAME)
        secret_client = SecretClient(vault_url=_KEYVAULT_URI, credential=self.credential)
        cert_client = CertificateClient(vault_url=_KEYVAULT_URI, credential=self.credential)

        cert_ref = cert_client.get_certificate(_CERT_NAME)
        secret = secret_client.get_secret(cert_ref.properties.name)
        pfx_data = base64.b64decode(secret.value)

        private_key, certificate, _ = pkcs12.load_key_and_certificates(pfx_data, None)
        if private_key is None or certificate is None:
            raise ValueError("Key Vault certificate must contain a certificate and private key")

        key_pem = private_key.private_bytes(
            encoding=serialization.Encoding.PEM,
            format=serialization.PrivateFormat.PKCS8,
            encryption_algorithm=serialization.NoEncryption(),
        )
        cert_pem = certificate.public_bytes(serialization.Encoding.PEM)

        if self._cert_directory is None:
            self._cert_directory = tempfile.TemporaryDirectory(prefix="icm_auth_")
        cert_file = tempfile.NamedTemporaryFile(
            delete=False, suffix=".pem", prefix="icm_cert_", dir=self._cert_directory.name,
        )
        cert_file.write(cert_pem)
        cert_file.close()

        key_file = tempfile.NamedTemporaryFile(
            delete=False, suffix=".pem", prefix="icm_key_", dir=self._cert_directory.name,
        )
        key_file.write(key_pem)
        key_file.close()

        self._cert_pem_path = cert_file.name
        self._key_pem_path = key_file.name
        logger.info("Certificate loaded into a process-private temporary directory")
        return self._cert_pem_path, self._key_pem_path

    def _get_session(self) -> requests.Session:
        """Persistent session: client cert in cert mode, bearer-per-request in MSI mode."""
        if self._session is None:
            self._session = requests.Session()
            self._session.verify = True
            if self._use_cert:
                cert_path, key_path = self._ensure_cert()
                self._session.cert = (cert_path, key_path)
        return self._session

    def _auth_headers(self) -> dict:
        """Authorization header for MSI mode; empty dict in cert mode."""
        if self._use_cert:
            return {}
        token = self.credential.get_token(_ICM_AUDIENCE).token
        return {"Authorization": f"Bearer {token}"}

    def warm_up(self):
        """Eagerly prepare auth and create the HTTP session (call at startup)."""
        self._get_session()
        if not self._use_cert:
            # Fail fast at startup if the MSI cannot acquire an ICM token.
            self.credential.get_token(_ICM_AUDIENCE)
        logger.info("ICM OData client warmed up (%s)", "cert" if self._use_cert else "msi")

    def _request(self, uri: str, timeout: int = 15) -> Optional[requests.Response]:
        """GET request (client cert in cert mode, bearer token in MSI mode)."""
        session = self._get_session()
        resp = session.get(uri, timeout=timeout, headers=self._auth_headers())
        return resp

    def _post(self, uri: str, json_body: dict, timeout: int = 30) -> requests.Response:
        """POST request (client cert in cert mode, bearer token in MSI mode)."""
        session = self._get_session()
        resp = session.post(uri, json=json_body, timeout=timeout, headers=self._auth_headers())
        return resp

    def _patch(self, uri: str, json_body: dict, timeout: int = 30) -> requests.Response:
        """PATCH request (client cert in cert mode, bearer token in MSI mode)."""
        session = self._get_session()
        resp = session.patch(uri, json=json_body, timeout=timeout, headers=self._auth_headers())
        return resp

    def post_discussion_entry(
        self, incident_id: str, text: str, submitted_by: str = "DRI Copilot"
    ) -> dict:
        """Post a new discussion entry to an IcM incident.

        Args:
            incident_id: The IcM incident ID.
            text: The discussion entry text (plain text or HTML).
            submitted_by: Display name for the author.

        Returns:
            A dict with 'success' (bool) and 'message' or 'error'.
        """
        incident_id = validate_incident_id(incident_id)
        if not text or not text.strip():
            return {"success": False, "error": "text is required"}

        uri = f"{_ICM_ENDPOINT}{self._api_prefix}/incidents({incident_id})"
        body = {
            "NewDescriptionEntry": {
                "Text": text.strip(),
                "RenderType": "Plaintext",
            }
        }
        try:
            logger.info("ICM OData PATCH discussion entry to incident %s (%d chars)", incident_id, len(text))
            resp = self._patch(uri, body)
            logger.info("ICM OData PATCH response: status=%d", resp.status_code)
            if resp.status_code in (200, 201, 204):
                return {"success": True, "message": f"Discussion entry posted to IcM {incident_id}"}
            else:
                logger.error("ICM OData PATCH failed: status=%d", resp.status_code)
                return {"success": False, "error": f"IcM returned HTTP {resp.status_code}"}
        except Exception as e:
            logger.error("ICM OData post_discussion_entry(%s) failed (%s)", incident_id, type(e).__name__)
            return {"success": False, "error": "IcM discussion update failed"}

    def get_incident(self, incident_id: str) -> Optional[dict]:
        """Fetch incident data by ID. Returns None on failure."""
        incident_id = validate_incident_id(incident_id)
        uri = f"{_ICM_ENDPOINT}{self._api_prefix}/incidents({incident_id})"
        try:
            logger.info("ICM OData calling %s", uri)
            resp = self._request(uri)
            logger.info("ICM OData response: status=%d", resp.status_code)
            resp.raise_for_status()
            return resp.json()
        except Exception as e:
            logger.error("ICM OData get_incident(%s) failed: %s", incident_id, e)
            return None

    def get_incident_discussion(self, incident_id: str) -> Optional[dict]:
        """Fetch discussion/description entries for an incident."""
        incident_id = validate_incident_id(incident_id)
        uri = f"{_ICM_ENDPOINT}{self._api_prefix}/incidents({incident_id})/DescriptionEntries?/$inlinecount=allpages"
        try:
            resp = self._request(uri)
            resp.raise_for_status()
            return resp.json()
        except Exception as e:
            logger.warning("ICM OData get_incident_discussion(%s) failed: %s", incident_id, e)
            return None

    def get_incident_rca(self, incident_id: str) -> Optional[dict]:
        """Fetch root cause analysis for an incident."""
        incident_id = validate_incident_id(incident_id)
        uri = f"{_ICM_ENDPOINT}{self._api_prefix}/incidents({incident_id})/RootCause"
        try:
            resp = self._request(uri)
            resp.raise_for_status()
            return resp.json()
        except Exception as e:
            logger.warning("ICM OData get_incident_rca(%s) failed: %s", incident_id, e)
            return None

    def get_full_incident(self, incident_id: str) -> Optional[dict]:
        """Fetch incident data, discussion, and RCA in parallel.

        Returns a combined dict with keys: incident, discussion, rca.
        Returns None if the base incident fetch fails.
        """
        incident_id = validate_incident_id(incident_id)
        futures = {
            _odata_pool.submit(self.get_incident, incident_id): "incident",
            _odata_pool.submit(self.get_incident_discussion, incident_id): "discussion",
            _odata_pool.submit(self.get_incident_rca, incident_id): "rca",
        }

        results = {}
        for future in as_completed(futures):
            key = futures[future]
            try:
                results[key] = future.result()
            except Exception as e:
                logger.error("get_full_incident: %s failed: %s", key, e)
                results[key] = None

        if results.get("incident") is None:
            return None

        return {
            "incident": results["incident"],
            "discussion": _extract_discussion_texts(results.get("discussion")),
            "rca": results.get("rca"),
            "partial_errors": [key for key in ("discussion", "rca") if results.get(key) is None],
        }


def _extract_discussion_texts(discussion_resp: Optional[dict]) -> list[str]:
    """Pull plain-text entries from the OData discussion response.

    Each entry goes through the 3-step sanitisation pipeline:
    1. HTML → text (preserving links as Markdown).
    2. Base64 inline images → ``[IMAGE_N]`` placeholders.
    3. Truncate to 10 000 characters.
    """
    if not discussion_resp:
        return []
    entries = discussion_resp.get("value", [])
    texts = []
    for entry in entries:
        raw = entry.get("Text") or entry.get("text") or ""
        if raw:
            text = sanitize_discussion_entry(raw)
            texts.append(text)
    return texts


def _format_live_incident(data: dict) -> dict:
    """Format the combined live incident data to a flat summary dict.

    The ICM OData ``/api/cert/`` endpoint returns PascalCase field names
    (e.g. ``Title``, ``Severity``, ``Status``).  This function maps them
    to the snake_case keys used elsewhere in the MCP server.
    """
    inc = data["incident"]

    # Custom fields are nested: CustomFieldGroups[*].CustomFields[*]
    custom_fields = {}
    for group in inc.get("CustomFieldGroups", []):
        for cf in group.get("CustomFields", []):
            name = cf.get("Name", "")
            val = cf.get("Value", "")
            if name and val not in (None, ""):
                custom_fields[name] = val

    # Source is a nested dict with CreatedBy
    source = inc.get("Source") or {}
    # AcknowledgementData is a nested dict
    ack_data = inc.get("AcknowledgementData") or {}

    # ICM OData returns the incident summary as HTML under "Summary".
    raw_summary = inc.get("Summary") or ""
    summary = sanitize_discussion_entry(raw_summary) if raw_summary else ""
    if raw_summary:
        logger.info(
            "_format_live_incident(%s): summary present (raw=%d chars, clean=%d chars)",
            inc.get("Id", ""), len(raw_summary), len(summary),
        )
    else:
        logger.warning(
            "_format_live_incident(%s): no 'Summary' field in live payload; available keys: %s",
            inc.get("Id", ""), sorted(inc.keys()),
        )

    return {
        "ticket_id": str(inc.get("Id", "")),
        "title": inc.get("Title", ""),
        "summary": summary,
        "severity": inc.get("Severity"),
        "state": inc.get("Status", ""),
        "owning_team": inc.get("OwningTeamName", ""),
        "owning_tenant": inc.get("OwningTenantName", ""),
        "created": inc.get("CreateDate", ""),
        "created_by": source.get("CreatedBy", ""),
        "assigned_to": inc.get("OwningContactAlias", ""),
        "acknowledged": ack_data.get("IsAcknowledged", False),
        "impact_start": inc.get("ImpactStartDate", ""),
        "environment": (inc.get("IncidentLocation") or {}).get("Environment", ""),
        "keywords": inc.get("Keywords", ""),
        "type": inc.get("IncidentType", ""),
        "is_customer_impacting": inc.get("IsCustomerImpacting", False),
        "custom_fields": custom_fields,
        "discussion": data.get("discussion", []),
        "rca": data.get("rca"),
        "source": "icm-odata-live",
        "partial_errors": data.get("partial_errors", []),
    }


# Module-level singleton
icm_client = IcmODataClient()

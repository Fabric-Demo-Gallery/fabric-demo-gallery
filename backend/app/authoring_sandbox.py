import asyncio
import json
import re
from urllib.parse import urlsplit
from uuid import UUID, uuid4

import httpx
from azure.identity.aio import AzureCliCredential, ManagedIdentityCredential

from app.auth import is_production
from app.authoring import AuthoringError
from app.authoring_build import MAX_SANDBOX_OUTPUT, GeneratedData, check_python, parse_generated_data
from app.authoring_runtime import _settle

ARM_API_VERSION = "2025-02-02-preview"
EXECUTION_API_VERSION = "2024-02-02-preview"
SESSION_API_VERSION = "2025-02-02-preview"
SESSION_SCOPE = "https://dynamicsessions.io/.default"
ARM_SCOPE = "https://management.azure.com/.default"


class SessionSandbox:
    def __init__(self, endpoint: str, resource_id: str, *, managed_identity_client_id: str = "", tenant_id: str = "", credential_factory=None, transport=None):
        resource = re.fullmatch(r"/subscriptions/([0-9a-f-]{36})/resourceGroups/([A-Za-z0-9_.()-]+)/providers/Microsoft.App/sessionPools/([A-Za-z0-9]+)", resource_id, re.IGNORECASE)
        parsed = urlsplit(endpoint)
        if not resource or parsed.scheme != "https" or not re.fullmatch(r"[a-z0-9-]+\.dynamicsessions\.io", parsed.netloc) or parsed.query or parsed.fragment:
            raise AuthoringError(503, "The isolated session pool configuration is invalid.")
        subscription, group, pool = resource.groups()
        UUID(subscription)
        expected_path = f"/subscriptions/{subscription}/resourceGroups/{group}/sessionPools/{pool}"
        if parsed.path.rstrip("/").casefold() != expected_path.casefold():
            raise AuthoringError(503, "The session endpoint does not match its configured Azure resource.")
        if managed_identity_client_id:
            UUID(managed_identity_client_id)
        self.endpoint = endpoint.rstrip("/")
        self.resource_id = resource_id
        self.client_id = managed_identity_client_id
        self.tenant_id = tenant_id
        self.credential_factory = credential_factory or self._credential
        self.transport = transport

    def _credential(self):
        if is_production():
            if not self.client_id:
                raise AuthoringError(503, "Production code execution requires an explicitly configured managed identity.")
            return ManagedIdentityCredential(client_id=self.client_id, connection_timeout=5, read_timeout=10, retry_total=0)
        return AzureCliCredential(tenant_id=self.tenant_id or None, process_timeout=10)

    async def _request(self, client, method, url, token, *, cleanup=False, **kwargs):
        async with client.stream(method, url, headers={"Authorization": f"Bearer {token}"}, **kwargs) as response:
            content = bytearray()
            async for chunk in response.aiter_bytes():
                content.extend(chunk)
                if len(content) > 2 * MAX_SANDBOX_OUTPUT + 32000:
                    raise AuthoringError(422, "The isolated execution response exceeded its size limit.")
            if cleanup and response.status_code in {204, 404}:
                return None
            try:
                result = json.loads(content)
            except (ValueError, UnicodeError):
                raise AuthoringError(502, "The isolated runner returned an invalid response.") from None
            if cleanup and response.status_code == 400 and isinstance(result, dict) and result.get("error", {}).get("code") == "SessionWithIdentifierNotFound":
                return None
            if response.status_code != 200 or not isinstance(result, dict):
                raise AuthoringError(503, f"The isolated runner request failed (HTTP {response.status_code}).")
            return result

    async def _verify_pool(self, client, credential):
        token = await credential.get_token(ARM_SCOPE)
        pool = await self._request(client, "GET", "https://management.azure.com" + self.resource_id, token.token, params={"api-version": ARM_API_VERSION})
        properties = pool.get("properties", {})
        lifecycle = properties.get("dynamicPoolConfiguration", {}).get("lifecycleConfiguration", {})
        cooldown = lifecycle.get("cooldownPeriodInSeconds")
        maximum = properties.get("scaleConfiguration", {}).get("maxConcurrentSessions")
        if (
            pool.get("id", "").casefold() != self.resource_id.casefold()
            or properties.get("poolManagementEndpoint", "").rstrip("/").casefold() != self.endpoint.casefold()
            or properties.get("containerType") != "PythonLTS"
            or properties.get("sessionNetworkConfiguration", {}).get("status") != "EgressDisabled"
            or pool.get("identity", {}).get("type", "None") != "None"
            or properties.get("managedIdentitySettings")
            or properties.get("secrets")
            or lifecycle.get("lifecycleType") != "Timed"
            or type(cooldown) is not int or not 1 <= cooldown <= 300
            or type(maximum) is not int or not 1 <= maximum <= 5
        ):
            raise AuthoringError(503, "The session pool does not satisfy the required isolation, identity, and lifetime policy.")

    async def __call__(self, source: str) -> GeneratedData:
        check_python(source, generator=True)
        identifier = uuid4().hex
        attempted = False
        async with self.credential_factory() as credential, httpx.AsyncClient(
            timeout=httpx.Timeout(65, connect=5), follow_redirects=False, transport=self.transport,
        ) as client:
            await self._verify_pool(client, credential)
            token = await credential.get_token(SESSION_SCOPE)
            try:
                async with asyncio.timeout(60):
                    attempted = True
                    response = await self._request(
                        client, "POST", self.endpoint + "/code/execute", token.token,
                        params={"api-version": EXECUTION_API_VERSION, "identifier": identifier},
                        json={"properties": {"codeInputType": "inline", "executionType": "synchronous", "code": source}},
                    )
                    properties = response.get("properties", {})
                    if not isinstance(properties, dict):
                        raise AuthoringError(502, "The isolated runner returned an invalid execution result.")
                    status = properties.get("status", properties.get("executionStatus"))
                    output = properties.get("stdout")
                    if status not in {"Success", "Succeeded", "Completed"} or properties.get("stderr") or properties.get("error") or not isinstance(output, str):
                        status_label = status if status in {"Success", "Succeeded", "Completed", "Failure", "Failed", "Running", "Pending"} else type(status).__name__
                        fields = ",".join(name for name in ("status", "executionStatus", "stdout", "stderr", "result", "executionResult", "error") if name in properties)
                        raise AuthoringError(422, f"The isolated data generator did not complete successfully (status={status_label}; stdout={type(output).__name__}; stderr={bool(properties.get('stderr'))}; fields={fields}).")
                    if len(output.encode()) > MAX_SANDBOX_OUTPUT:
                        raise AuthoringError(422, "Generated data exceeded the sandbox output limit.")
                    return parse_generated_data(output)
            finally:
                if attempted:
                    async def terminate():
                        async with asyncio.timeout(15):
                            await self._request(client, "DELETE", self.endpoint + "/session", token.token, cleanup=True, params={"api-version": SESSION_API_VERSION, "identifier": identifier})
                    try:
                        _, cancelled = await _settle(terminate())
                    except (AuthoringError, httpx.HTTPError, TimeoutError):
                        raise AuthoringError(503, "Session cleanup could not be confirmed. This execution is not eligible for validation.") from None
                    if cancelled:
                        raise asyncio.CancelledError
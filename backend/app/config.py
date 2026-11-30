from pydantic_settings import BaseSettings
from pydantic import Field
from functools import lru_cache


class Settings(BaseSettings):
    azure_client_id: str = ""  # Required in production; optional for local dev (az CLI auth)
    azure_tenant_id: str = ""  # Required in production; optional for local dev
    azure_client_secret: str = ""  # Not used for SPA flow, kept for future OBO
    frontend_url: str = "http://localhost:3000"
    fabric_api_base: str = "https://api.fabric.microsoft.com/v1"
    fabby_azure_openai_endpoint: str = ""
    fabby_azure_openai_deployment: str = ""
    fabby_reasoning_effort: str = ""
    fabby_managed_identity_client_id: str = ""
    fabby_enabled: bool = True
    fabby_rate_limit_path: str = ""
    authoring_enabled: bool = False
    authoring_store_path: str = ""
    authoring_database_url: str = Field(default="", repr=False)
    authoring_database_managed_identity_client_id: str = ""
    authoring_allowed_owners: list[str] = Field(default_factory=list)
    authoring_sandbox_image: str = ""
    authoring_session_pool_endpoint: str = ""
    authoring_session_pool_resource_id: str = ""
    authoring_sandbox_managed_identity_client_id: str = ""
    authoring_validation_enabled: bool = False
    authoring_validation_capacity_id: str = ""
    authoring_validation_tenant_id: str = ""
    authoring_validation_owner: str = ""
    authoring_validation_managed_identity_client_id: str = ""

    model_config = {"env_file": ".env", "env_file_encoding": "utf-8"}


@lru_cache
def get_settings() -> Settings:
    return Settings()

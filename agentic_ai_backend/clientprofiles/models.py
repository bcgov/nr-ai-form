"""Multitenancy data models for the Cosmos DB client profile layer.

This module defines the Pydantic models that represent per-tenant configuration
documents stored in Azure Cosmos DB. Each tenant (client application) has a
ClientProfile document that describes its sub-agents, prompt paths, tenant
resources, and CORS origins. These models provide typed, validated access to
the document fields while tolerating the extra metadata fields that Cosmos DB
adds to every document.
"""

import re
from typing import Any, List, Literal, Optional
from urllib.parse import urlparse

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator


# Before config.mcpServers, tenants picked hard-coded tool sets by name in config.mcpTools.
# Profile validation rejects it, and the FormSupportAgent refuses it, rather than run without tools.
LEGACY_MCP_TOOLS_KEY = "mcpTools"
LEGACY_MCP_TOOLS_MESSAGE = (
    "formSupportAgent config.mcpTools (tool set names) is no longer supported: "
    "list the remote MCP servers in config.mcpServers, each with its name and url."
)


def _is_missing(value: Any) -> bool:
    return value in (None, "")


class ConversationAgentConfig(BaseModel):
    """Known conversation-agent config keys; extra keys are preserved for rollout safety."""

    model_config = ConfigDict(extra="allow")

    conversationAgentMode: Literal["knowledgebase", "llm"] | None = None
    azureSearchIndexName: str | None = None
    azureSearchKnowledgeAgentName: str | None = None
    azureSearchKnowledgeAgentApiVersion: str | None = None
    azureSearchKnowledgeAgentRequestMode: Literal["messages", "intents"] | None = None
    azureSearchKnowledgeAgentOutputMode: Literal["answerSynthesis", "extractiveData"] | None = None
    azureSearchKnowledgeAgentReasoningEffort: Literal["minimal", "low", "medium"] | None = None
    azureSearchKnowledgeAgentMaxOutputSize: int | None = None
    azureSearchKnowledgeAgentMaxRuntimeSeconds: int | None = None
    azureSearchKnowledgeAgentMaxHistoryMessages: int | None = None
    azureSearchTop: int | None = None
    azureSearchTrimLength: int | None = None
    azureSearchEnableTrimming: bool | None = None
    azureSearchIncludeTotalCount: bool | None = None
    azureSearchQueryType: str | None = None
    azureSearchSemanticConfiguration: str | None = None
    azureSearchQueryCaption: str | None = None
    azureSearchQueryAnswer: str | None = None
    azureSearchQueryAnswerCount: int | None = None
    azureSearchQueryLanguage: str | None = None
    azureOpenaiChatDeploymentName: str | None = None
    azureOpenaiApiVersion: str | None = None
    agentMaxTokens: int | None = None
    agentTemperature: float | None = None


# RFC 6750 bearer token characters (token68), e.g. the hex of `openssl rand -hex 32`.
_BEARER_TOKEN = re.compile(r"[A-Za-z0-9\-._~+/]+=*")


class McpServerConfig(BaseModel):
    """A remote MCP server (Streamable HTTP) whose tools the FormSupportAgent registers."""

    model_config = ConfigDict(extra="allow")

    # Names the MCP client in the agent; unique within a tenant.
    name: str
    # Absolute http(s) URL of the server's Streamable HTTP endpoint, e.g.
    # http://remote-mcp-servers:8004/livestock/mcp
    url: str
    # Timeout for each request to the server. Unset: the FormSupportAgent default (30 s).
    requestTimeoutSeconds: int | None = Field(default=None, gt=0)
    # Only these tools of the server are given to the agent. Unset: all of them.
    allowedTools: List[str] | None = None
    # Bearer token for a server that requires one (the server's MCP_AUTH_TOKENS); the
    # agent sends "Authorization: Bearer <token>". A secret: set it only in the profile
    # document in Cosmos DB, never in the profile files in git (seed/, prod/). Left out
    # of repr, so a model printed in a log or an error does not show it.
    authToken: str | None = Field(default=None, repr=False)

    @field_validator("name")
    @classmethod
    def _name_required(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("name is required")
        return value

    @field_validator("url")
    @classmethod
    def _absolute_http_url(cls, value: str) -> str:
        value = value.strip()
        parsed = urlparse(value)
        if parsed.scheme not in ("http", "https") or not parsed.netloc:
            raise ValueError(f"url must be an absolute http(s) URL, got {value!r}")
        return value

    @model_validator(mode="before")
    @classmethod
    def _mask_invalid_auth_token(cls, data: Any) -> Any:
        if isinstance(data, dict):
            if "authTokenEnv" in data:
                # Retired: the agent no longer reads the token from its environment.
                raise ValueError("authTokenEnv is no longer supported: put the server's bearer token in authToken")
            # A validation error repeats its input, and the token must not reach the
            # logs: replace an invalid value before it is checked.
            value = data.get("authToken")
            if value is not None and not (isinstance(value, str) and _BEARER_TOKEN.fullmatch(value.strip())):
                data = {**data, "authToken": "<hidden: not a valid token>"}
        return data

    @field_validator("authToken")
    @classmethod
    def _bearer_token(cls, value: str | None) -> str | None:
        if value is None:
            return None
        value = value.strip()
        if not _BEARER_TOKEN.fullmatch(value):
            raise ValueError("authToken must be a bearer token: letters, digits and -._~+/ with no spaces")
        return value

    @field_validator("allowedTools")
    @classmethod
    def _allowed_tools_not_empty(cls, value: List[str] | None) -> List[str] | None:
        # The MCP client treats an empty list as "all tools", the opposite of what it reads as.
        if value is not None and not value:
            raise ValueError("allowedTools must name at least one tool; omit it to allow all tools")
        return value


class FormSupportAgentConfig(BaseModel):
    """Known form-support config keys; extra keys are preserved for rollout safety."""

    model_config = ConfigDict(extra="allow")

    formDefinitionContainer: str | None = None
    stepBasedPromptContainer: str | None = None
    azureOpenaiChatDeploymentName: str | None = None
    azureOpenaiApiVersion: str | None = None
    # Remote MCP servers whose tools the FormSupportAgent registers for this tenant
    # (see agents/formsupportagent/local_mcp/toolregistry.py). Empty means no tools.
    mcpServers: List[McpServerConfig] = Field(default_factory=list)

    @field_validator("mcpServers")
    @classmethod
    def _unique_server_names(cls, servers: List[McpServerConfig]) -> List[McpServerConfig]:
        names = [server.name for server in servers]
        duplicates = sorted({name for name in names if names.count(name) > 1})
        if duplicates:
            raise ValueError(f"mcpServers names must be unique; duplicated: {', '.join(duplicates)}")
        return servers


class OrchestratorRuntimeSettings(BaseModel):
    """Tenant-specific orchestrator runtime configuration from tenantResources.config."""

    model_config = ConfigDict(extra="allow")

    azureOpenAIChatDeploymentName: str | None = None
    azureOpenAIApiVersion: str | None = None
    azureOpenAIAggregatorChatDeploymentName: str | None = None
    azureOpenAIAggregatorMaxCompletionTokens: int | None = None
    formStepNumber: str | None = None
    a2aClientTimeoutSeconds: int | None = None
    edgeCasePolicy: Literal["default", "custom"] = "default"

    @field_validator("azureOpenAIAggregatorMaxCompletionTokens", "a2aClientTimeoutSeconds", mode="before")
    @classmethod
    def _parse_optional_int(cls, value: Any) -> int | None:
        if _is_missing(value):
            return None
        return int(value)

    @field_validator("formStepNumber", mode="before")
    @classmethod
    def _parse_optional_step(cls, value: Any) -> str | None:
        if _is_missing(value):
            return None
        return str(value)


class OrchestratorPrompts(BaseModel):
    """Paths to orchestrator-level prompt/asset templates in blob storage."""

    dispatcher: str
    aggregator: str
    # Structured JSON assets (not LLM prompt Markdown): edgeCases holds this
    # tenant's category-template blob directory, required only when
    # edgeCasePolicy is "custom". gracefulDecline holds the no-answer
    # first/second-attempt copy and is optional for every tenant regardless
    # of edgeCasePolicy.
    edgeCases: str | None = None
    gracefulDecline: str | None = None
    # Blob directory holding stepmapper.json (form step intent mapper). Required
    # only when the tenant's dispatcher prompt references $mapper_json.
    formMapper: str | None = None


class TenantResources(BaseModel):
    """Shared storage and orchestrator-level prompt configuration for a tenant.

    Contains prompt paths needed by the orchestrator to load tenant-specific dispatcher and aggregator prompts.
    """

    prompts: OrchestratorPrompts
    config: OrchestratorRuntimeSettings = Field(default_factory=OrchestratorRuntimeSettings)


class SubAgentConfig(BaseModel):
    """Configuration for a supported sub-agent within a tenant profile."""

    agentType: Literal["conversationAgent", "formSupportAgent"]
    enabled: bool = True
    promptPath: Optional[str] = None
    config: ConversationAgentConfig | FormSupportAgentConfig = Field(default_factory=ConversationAgentConfig)

    @model_validator(mode="before")
    @classmethod
    def _coerce_config_for_agent_type(cls, data: Any) -> Any:
        if not isinstance(data, dict):
            return data

        agent_type = data.get("agentType")
        raw_config = data.get("config") or {}
        if agent_type == "conversationAgent":
            data = {**data, "config": ConversationAgentConfig.model_validate(raw_config)}
        elif agent_type == "formSupportAgent":
            data = {**data, "config": FormSupportAgentConfig.model_validate(raw_config)}
        return data


class ClientProfile(BaseModel):
    """A single tenant's configuration document from Azure Cosmos DB.

    Represents the complete profile for one client application, including
    its sub-agent definitions, tenant resources, and allowed CORS origins.
    """

    # Silently drop unknown Cosmos DB system fields (_rid, _self, _etag, _ts,
    # _attachments, id, etc.) that are present on every document but are not
    # part of our domain model. Without this, Pydantic would raise a
    # ValidationError on deserialisation.
    model_config = {"extra": "ignore"}

    # clientId doubles as both the Cosmos DB document `id` and the partition
    # key value, enabling O(1) point reads without cross-partition queries.
    clientId: str
    clientName: str
    corsOrigins: List[str] = Field(default_factory=list)
    tenantResources: Optional[TenantResources] = None
    subAgents: List[SubAgentConfig] = Field(default_factory=list)

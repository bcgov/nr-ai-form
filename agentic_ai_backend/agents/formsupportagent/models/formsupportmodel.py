
# Pydantic models for request/response

from pydantic import BaseModel
from typing import Any, Optional, TypedDict, Union


class McpServerSettings(TypedDict, total=False):
    """One remote MCP server in config.mcpServers; validated by clientprofiles.McpServerConfig.

    Pydantic drops keys a TypedDict does not declare when it parses an invoke
    request, so every McpServerConfig field must be listed here to reach the agent.
    """

    name: str
    url: str
    requestTimeoutSeconds: int
    allowedTools: list[str]
    # The server's bearer token, from the tenant's profile in Cosmos DB.
    authToken: str
    # Retired: declared only so it reaches clientprofiles.McpServerConfig, which rejects it.
    authTokenEnv: str


class FormSupportAgentConfig(TypedDict, total=False):
    """The 'config' block for a Form Support Agent sub-agent in the client profile."""

    formDefinitionContainer: str
    stepBasedPromptContainer: str
    azureOpenaiChatDeploymentName: str
    azureOpenaiApiVersion: str
    # Remote MCP servers whose tools the agent registers (see local_mcp/toolregistry.py), e.g.
    # [{"name": "livestock-water-consumption", "url": "http://remote-mcp-servers:8004/livestock/mcp"}]
    mcpServers: list[McpServerSettings]
    # Retired list of tool set names. Declared only so it reaches local_mcp/toolregistry.py,
    # which rejects it; pydantic drops undeclared TypedDict keys.
    mcpTools: list[Any]


class FormSupportAgentClientSettings(TypedDict):
    """The full client_settings dict passed to FormSupportAgent invoke requests."""

    agentType: str
    enabled: bool
    clientId: str
    configFingerprint: str
    promptPath: str
    config: FormSupportAgentConfig


class HistoryTurn(BaseModel):
    role: str
    text: str


class InvokeRequest(BaseModel):
    query: str
    session_id: Optional[str] = None
    step_number: Union[int, str]  # Required step identifier
    client_settings: FormSupportAgentClientSettings
    history: Optional[list[HistoryTurn]] = None


class InvokeResponse(BaseModel):
    response: str
    session_id: Optional[str] = None

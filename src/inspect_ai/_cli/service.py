from inspect_ai_service.client import InspectServiceClient

INSPECT_SERVER_URL_ENV = "INSPECT_SERVER_URL"
INSPECT_SERVER_TOKEN_ENV = "INSPECT_SERVER_TOKEN"


def service_client(server: str, token: str | None = None) -> InspectServiceClient:
    """Create a service client for the orchestration control plane."""

    return InspectServiceClient(server, token=token)

"""Common base for the OAuth/OIDC login providers."""
from abc import ABC, abstractmethod
from typing import Any, Dict

from fastapi import Request


def claim_is_true(value: Any) -> bool:
    """OIDC boolean claims sometimes arrive as strings ("true")."""
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        return value.strip().lower() == "true"
    return False


class OAuthProvider(ABC):
    """Base class for all OAuth providers"""
    
    # Provider identifier - should be unique and lowercase
    provider_id = "base"
    
    # Display name for UI
    display_name = "Base Provider"
    
    # Icon class (for UI rendering, e.g. Font Awesome)
    icon_class = "fas fa-sign-in-alt"
    
    # Default button color (hex or valid CSS color name)
    button_color = "#333333"
    
    def __init__(self):
        self.client = None
        self.initialize_client()
    
    @abstractmethod
    def initialize_client(self):
        """Initialize the specific OAuth client"""
        pass
        
    @abstractmethod
    async def get_login_url(self, request: Request, redirect_uri: str) -> str:
        """Get the authorization URL for this provider"""
        pass
        
    @abstractmethod
    async def get_user_info(self, request: Request, redirect_uri: str, code: str) -> Dict[str, Any]:
        """Get user information from the provider"""
        pass
    
    def get_normalized_user_data(self, user_info: Dict[str, Any]) -> Dict[str, Any]:
        """
        Normalize provider-specific user data into a standard format
        
        Returns:
            Dict with standard fields:
                - id: Unique identifier from provider
                - email: User email (if available)
                - name: User's full/display name
                - first_name: User's first name (if available)
                - last_name: User's last name (if available)
                - picture: URL to user's avatar/picture (if available)
                - email_verified: True only if the provider asserts the
                  address is verified (used to decide account linking)
                - raw: The original user_info dict
        """
        # Default implementation - should be overridden by providers
        return {
            "id": str(user_info.get("id", "")),
            "email": user_info.get("email"),
            "name": user_info.get("name"),
            "first_name": user_info.get("given_name"),
            "last_name": user_info.get("family_name"),
            "picture": user_info.get("picture"),
            "email_verified": claim_is_true(user_info.get("email_verified")),
            "raw": user_info
        }

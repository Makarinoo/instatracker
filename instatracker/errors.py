"""Exceptions shared by every module. Messages are French and shown to the user as-is."""
from __future__ import annotations


class InstaTrackerError(Exception):
    """Base class. `kind` is a stable machine-readable code sent to the UI."""

    kind = "internal"
    http_status = 500
    default_message = "Une erreur inattendue s'est produite."

    def __init__(self, message: str | None = None, *, detail: str | None = None):
        self.message = message or self.default_message
        self.detail = detail  # technical detail for logs, never shown as the main message
        super().__init__(self.message)


# ----- Instagram ------------------------------------------------------------ #
class IGError(InstaTrackerError):
    kind = "instagram"
    http_status = 502
    default_message = "Instagram a renvoyé une erreur."

    def __init__(self, message: str | None = None, *, status: int | None = None,
                 detail: str | None = None):
        super().__init__(message, detail=detail)
        self.status = status


class RateLimited(IGError):
    kind = "rate_limited"
    http_status = 429
    default_message = "Instagram demande de patienter avant de continuer."

    def __init__(self, message: str | None = None, *, retry_after: float | None = None, **kw):
        super().__init__(message, **kw)
        self.retry_after = retry_after


class LoginRequired(IGError):
    kind = "login_required"
    http_status = 401
    default_message = "Ta session Instagram a expiré. Reconnecte-toi."


class CheckpointRequired(IGError):
    kind = "checkpoint"
    http_status = 403
    default_message = ("Instagram demande une vérification de sécurité. "
                       "Ouvre Instagram depuis InstaTracker pour la valider, puis relance.")

    def __init__(self, message: str | None = None, *, checkpoint_url: str | None = None, **kw):
        super().__init__(message, **kw)
        self.checkpoint_url = checkpoint_url


class NotFound(IGError):
    kind = "not_found"
    http_status = 404
    default_message = "Compte Instagram introuvable."


class PrivateProfile(IGError):
    kind = "private"
    http_status = 403
    default_message = "Ce compte est privé : tu dois y être abonné pour voir ses listes."


class NetworkError(IGError):
    kind = "network"
    http_status = 503
    default_message = "Impossible de joindre Instagram. Vérifie ta connexion internet."


class UnexpectedResponse(IGError):
    kind = "unexpected"
    http_status = 502
    default_message = "Réponse inattendue d'Instagram (le site a peut-être changé)."


# ----- App ------------------------------------------------------------------ #
class Cancelled(InstaTrackerError):
    kind = "cancelled"
    http_status = 409
    default_message = "Opération annulée."


class NoSession(InstaTrackerError):
    kind = "no_session"
    http_status = 401
    default_message = "Aucun compte Instagram connecté."


class UserError(InstaTrackerError):
    """Invalid input from the user -> HTTP 400."""

    kind = "invalid"
    http_status = 400
    default_message = "Requête invalide."


class NotFoundLocal(InstaTrackerError):
    """Unknown id in the local database -> HTTP 404."""

    kind = "missing"
    http_status = 404
    default_message = "Élément introuvable."


class Conflict(InstaTrackerError):
    """Action impossible in the current state -> HTTP 409."""

    kind = "conflict"
    http_status = 409
    default_message = "Action impossible pour le moment."

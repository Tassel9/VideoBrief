"""Typed failures for the framework-independent coordination runtime."""

from __future__ import annotations


class CoordinationError(RuntimeError):
    code = "COORDINATION_ERROR"


class CoordinationNotFoundError(CoordinationError):
    code = "COORDINATION_NOT_FOUND"


class CoordinationAuthorizationError(CoordinationError):
    code = "COORDINATION_FORBIDDEN"


class CoordinationVersionConflictError(CoordinationError):
    code = "COORDINATION_VERSION_CONFLICT"


class InvalidCoordinationTransitionError(CoordinationError):
    code = "COORDINATION_INVALID_TRANSITION"


class StaleLeaseError(CoordinationVersionConflictError):
    code = "COORDINATION_STALE_LEASE"


class ReviewUnavailableError(CoordinationError):
    code = "COORDINATION_REVIEW_UNAVAILABLE"


class UnsafeFallbackError(CoordinationError):
    code = "COORDINATION_UNSAFE_FALLBACK"


class CoordinationConfigurationError(CoordinationError):
    code = "COORDINATION_CONFIGURATION_ERROR"

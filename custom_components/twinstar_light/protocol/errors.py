"""Typed exception hierarchy for the Twinstar LightControl BLE protocol."""

from __future__ import annotations


class TwinstarError(Exception):
    """Base exception for all Twinstar protocol and transport errors."""


class TwinstarConnectionError(TwinstarError):
    """Raised when a BLE connection or GATT transport operation fails."""


class DeviceBusyError(TwinstarConnectionError):
    """Raised when the controller cannot be reached because it is busy or not advertising."""


class NotTwinstarDeviceError(TwinstarConnectionError):
    """Raised when a connected BLE device lacks the required Twinstar GATT layout."""


class ProtocolError(TwinstarError):
    """Base exception for protocol-level framing, parsing, and command errors."""


class MalformedReplyError(ProtocolError):
    """Raised when a device reply cannot be parsed into the expected structure."""


class UnexpectedReplyError(ProtocolError):
    """Raised when 0xfef4 changes to a reply whose shape does not match the sent query."""


class NoReplyError(ProtocolError):
    """Raised when 0xfef4 remains unchanged after sending a query and exhausting retries."""


class UnsupportedCommandError(ProtocolError):
    """Raised when a command or feature is not supported by the target controller model."""


class ForbiddenCommandError(TwinstarError):
    """Raised when a dangerous or prohibited BLE operation is attempted."""

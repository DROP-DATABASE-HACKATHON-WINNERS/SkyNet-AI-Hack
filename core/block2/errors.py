"""Failures of the service, distinct from a valid but undetermined emotion."""


class InvalidInput(ValueError):
    pass


class NotConfigured(RuntimeError):
    pass


class UpstreamFailure(RuntimeError):
    pass


class Busy(RuntimeError):
    pass

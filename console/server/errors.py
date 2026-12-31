from __future__ import annotations


class ControlError(RuntimeError):
    """A refusal the console can show verbatim, carrying its HTTP status.

    Lives in its own module so that both the control layer and the cleanup
    helper can raise the same operator-facing error without importing each
    other.
    """

    def __init__(self, detail: str, status_code: int = 409) -> None:
        super().__init__(detail)
        self.detail = detail
        self.status_code = status_code

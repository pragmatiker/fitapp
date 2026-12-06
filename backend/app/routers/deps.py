from contextlib import contextmanager

from fastapi import HTTPException

from .. import crud


@contextmanager
def http_errors():
    """Map crud errors to HTTP status codes."""
    try:
        yield
    except crud.NotFound as e:
        raise HTTPException(404, f"not found: {e}") from e
    except ValueError as e:
        raise HTTPException(422, str(e)) from e

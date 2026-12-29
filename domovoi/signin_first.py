"""A raised body limit is for a caller who is signed in for it.

FastAPI reads a ``File()``, ``Form()`` or JSON-model body BEFORE it solves
the route's dependencies. Under a limit raised above the ordinary request
size (domovoi/transport_guard.py), the sign-in gate therefore ran only
after anyone's upload was already in memory or spooled to disk.

A limit is keyed by path prefix, for every method, so a neighbour whose path
parameter can spell the prefix's word is under it too (``PATCH
/api/voices/{voice_id}`` asked as ``/api/voices/piper``).

A router with such a route takes ``route_class=SignInBeforeBodyRoute``: the
route's own sign-in gates then run first, on the headers alone, and again
as ordinary dependencies. A handler that reads its body itself (no body
parameters) needs nothing: its dependencies have run by then.
``domovoi/tests/test_upload_limits.py`` walks both apps for a route that
was missed.
"""

from __future__ import annotations

from typing import Any, Iterator

from fastapi.routing import APIRoute
from starlette.requests import Request

from domovoi import admin_auth
from domovoi.auth import require_admin
from domovoi.transport_guard import DEFAULT_MAX_BODY_BYTES, body_limit_for

#: The dependencies that say who the caller is, from the request's headers
#: alone. Not ``require_admin_read``: a cookie passes it, so it is no gate
#: for a write.
SIGN_IN_GATES = frozenset({
    require_admin,
    admin_auth.require_admin_mutation,
    admin_auth.require_admin_security,
    admin_auth.require_device,
    admin_auth.require_device_read,
    admin_auth.require_device_after_setup,
})


def sign_in_gates(dependant: Any) -> Iterator[Any]:
    """A route's sign-in gates, a gate's own sub-gate before it."""
    for dep in dependant.dependencies:
        yield from sign_in_gates(dep)
        if dep.call in SIGN_IN_GATES:
            yield dep.call


class SignInBeforeBodyRoute(APIRoute):
    def get_route_handler(self):
        handler = super().get_route_handler()
        if self.body_field is None:
            return handler

        async def signed_in_first(request: Request):
            if body_limit_for(request.scope["path"], request.method) > DEFAULT_MAX_BODY_BYTES:
                overridden = request.app.dependency_overrides
                for gate in sign_in_gates(self.dependant):
                    if gate not in overridden:
                        await gate(request)
            return await handler(request)

        return signed_in_first

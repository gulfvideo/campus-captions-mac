"""Is the program on this loopback port our relay? Ask before sending a secret.

The launchers used to find out by sending the operator token to whatever
answered on the port and looking for two JSON keys - which hands the token to
any program that got there first. Now they send a random nonce to the relay's
unauthenticated /api/hello and check the answer: an HMAC of the nonce and the
port the relay is listening on, keyed by the operator token. Only a process
that knows the token can answer, and binding the port into the proof stops a
squatter from forwarding the nonce to the real relay on a different port.

Pure standard library: launch.py imports it before the virtual env exists.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import secrets
import urllib.request


def proof(token: str, nonce: str, port: int) -> str:
    message = f"campus-captions-relay:{port}:{nonce}".encode()
    return hmac.new(token.encode(), message, hashlib.sha256).hexdigest()


def is_our_relay(port: int, token: str, timeout: float = 1.5) -> bool:
    """True only when the listener on 127.0.0.1:port proves it holds `token`.
    Sends nothing secret. Any failure (nothing there, wrong answer, a server
    without /api/hello) is False."""
    nonce = secrets.token_hex(16)
    try:
        with urllib.request.urlopen(
                f"http://127.0.0.1:{port}/api/hello?nonce={nonce}",
                timeout=timeout) as response:
            answer = json.load(response).get("proof", "")
    except Exception:
        return False
    return isinstance(answer, str) and hmac.compare_digest(
        answer, proof(token, nonce, port))


def status(port: int, token: str, timeout: float = 2.0) -> dict:
    """/api/status from our relay, with the bearer sent only after the relay
    has proved itself. Raises OSError when it cannot or will not."""
    if not is_our_relay(port, token, timeout):
        raise OSError(f"no relay of ours on port {port}")
    request = urllib.request.Request(
        f"http://127.0.0.1:{port}/api/status",
        headers={"Authorization": f"Bearer {token}"})
    # ponytail: verify-then-request is two connections; a squatter would have
    # to take the port in the gap between them while our relay holds it.
    with urllib.request.urlopen(request, timeout=timeout) as response:
        return json.load(response)

"""The authentication layer: accounts, passwords, sessions, CSRF, and throttling.

Nothing in this package knows about HTTP or SQL. The HTTP adapter
(auth_routes.py) reads cookies and headers into a `Presented` value and calls
`AuthService`; the service reaches accounts only through the Storage
interface (store.py).

    tokens.py     opaque random secrets and the digests the server keeps of them
    policy.py     which usernames and passwords are acceptable; the blocklist
    passwords.py  Argon2id password verifiers (argon2-cffi)
    sessions.py   server-side sessions, kept in this process only
    csrf.py       CSRF contexts for requests made before sign-in
    throttle.py   sliding-window limits on attempts and failures
    service.py    AuthService: registration, sign-in, sign-out, password change,
                  and the checks every protected request must pass

This file imports nothing, so importing one piece does not load the others.
"""

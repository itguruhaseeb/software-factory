"""Single sign-on with OpenID Connect. Standard library only.

The flow is the authorization code flow with PKCE (S256), `state` and `nonce`:

1. `/login/sso` makes a flow: a random state, a nonce and a PKCE verifier. It keeps them in memory
   for ten minutes, puts the state in a short cookie, and sends the browser to the provider.
2. The provider sends the browser back to `/login/sso/callback` with a code and the state.
3. The app checks the state against the cookie and its memory, and uses the flow once.
4. It trades the code for tokens at the token endpoint, with the client secret and the verifier.
5. It checks the id_token's claims, then asks the userinfo endpoint who the person is.

The standard library cannot check an RS256 signature, so the app does not verify the id_token's
signature. OpenID Connect Core 1.0, section 3.1.3.7, allows this: the tokens come straight from the
token endpoint over TLS, and the client authenticated itself to get them. The app still checks the
claims it can check without a signature (iss, aud, azp, exp and nonce), and it takes the person's
email from the userinfo endpoint, called over TLS with the access token.

The issuer must use https. Only an issuer on this machine (localhost or 127.0.0.1) may use http,
for tests and local trials.
"""
from __future__ import annotations

import base64
import hashlib
import json
import os
import secrets
import threading
import time
import tomllib
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import quote, urlencode, urlsplit

from ..config import FILE, ConfigError
from .auth import ROLES

FLOW_S = 600            # a sign-in must finish within ten minutes
MAX_FLOWS = 1000        # flows in progress kept in memory; the oldest go first
HTTP_TIMEOUT_S = 10
DISCOVERY_S = 3600      # how long the discovery document is kept
LEEWAY_S = 60           # clock difference allowed when checking exp
STATE_COOKIE = "factory_sso"
LOCAL_HOSTS = ("localhost", "127.0.0.1", "::1")


class SSOError(Exception):
    """A sign-in that cannot finish. The message is safe to show on the login page."""


@dataclass
class SSOSettings:
    issuer: str
    client_id: str
    client_secret: str = field(repr=False)
    client_secret_env: str = ""
    allowed_domains: tuple[str, ...] = ()
    default_role: str = "requester"
    button_label: str = "Sign in with single sign-on"


@dataclass
class WebSettings:
    """The `[web]` table of factory.toml. Read when `factory serve` starts."""
    password_login: bool = True
    sso: SSOSettings | None = None
    database_url: str = field(default="", repr=False)   # empty means SQLite in the data folder
    database_url_env: str = ""


def _local(url: str) -> bool:
    return urlsplit(url).hostname in LOCAL_HOSTS


def _check_url(url: str, what: str) -> None:
    parts = urlsplit(url)
    if parts.scheme == "https" and parts.hostname:
        return
    if parts.scheme == "http" and parts.hostname in LOCAL_HOSTS:
        return
    raise ConfigError(f"{FILE}: {what} must be an https address (http only for localhost), not {url!r}")


def load_web(path: Path | None, env: dict | None = None) -> WebSettings:
    """Read `[web]` and `[web.sso]` from a factory.toml. No file or no table gives the defaults."""
    env = os.environ if env is None else env
    if path is None or not Path(path).exists():
        return WebSettings()
    try:
        raw = tomllib.loads(Path(path).read_text())
    except tomllib.TOMLDecodeError as err:
        raise ConfigError(f"{FILE} is not valid TOML: {err}") from err
    web = raw.get("web", {})
    if not isinstance(web, dict):
        raise ConfigError(f"{FILE}: [web] must be a table")
    if "database_url" in web:
        raise ConfigError(f"{FILE}: do not put the database address in the file, because it holds a password. Put it "
                          "in an environment variable and name that variable in web.database_url_env")
    unknown = set(web) - {"password_login", "sso", "database_url_env"}
    if unknown:
        raise ConfigError(f"{FILE}: unknown key in [web]: {', '.join(sorted(unknown))}")
    password_login = web.get("password_login", True)
    if not isinstance(password_login, bool):
        raise ConfigError(f"{FILE}: web.password_login must be true or false")
    sso = _load_sso(web["sso"], env) if "sso" in web else None
    if not password_login and sso is None:
        raise ConfigError(f"{FILE}: web.password_login = false needs a [web.sso] table, or nobody could sign in")
    db_env, db_url = _load_database(web, env)
    return WebSettings(password_login=password_login, sso=sso, database_url=db_url, database_url_env=db_env)


def _load_database(web: dict, env) -> tuple[str, str]:
    """web.database_url_env names the environment variable that holds a postgresql:// address."""
    if "database_url_env" not in web:
        return "", ""
    name = web["database_url_env"]
    if not isinstance(name, str) or not name.strip():
        raise ConfigError(f"{FILE}: web.database_url_env must name an environment variable")
    name = name.strip()
    url = env.get(name, "").strip()
    if not url:
        raise ConfigError(f"Postgres needs its address in the environment variable {name}, which is not set "
                          f"(web.database_url_env in {FILE})")
    if urlsplit(url).scheme not in ("postgres", "postgresql"):
        raise ConfigError(f"the environment variable {name} must hold a postgresql:// address "
                          f"(web.database_url_env in {FILE}). Leave database_url_env out to use SQLite.")
    return name, url


def _load_sso(table, env) -> SSOSettings:
    if not isinstance(table, dict):
        raise ConfigError(f"{FILE}: [web.sso] must be a table")
    known = {"issuer", "client_id", "client_secret_env", "allowed_domains", "default_role", "button_label"}
    unknown = set(table) - known
    if "client_secret" in unknown:
        raise ConfigError(f"{FILE}: do not put the client secret in the file. Put it in an environment variable and "
                          "name that variable in web.sso.client_secret_env")
    if unknown:
        raise ConfigError(f"{FILE}: unknown key in [web.sso]: {', '.join(sorted(unknown))}")
    for key in ("issuer", "client_id", "client_secret_env"):
        if not isinstance(table.get(key), str) or not table[key].strip():
            raise ConfigError(f"{FILE}: web.sso.{key} is required")
    issuer = table["issuer"].strip().rstrip("/")
    _check_url(issuer, "web.sso.issuer")
    domains = table.get("allowed_domains", [])
    if not isinstance(domains, list) or not all(isinstance(d, str) for d in domains):
        raise ConfigError(f"{FILE}: web.sso.allowed_domains must be a list of email domains")
    role = table.get("default_role", "requester")
    if role not in ROLES:
        raise ConfigError(f"{FILE}: web.sso.default_role must be one of {', '.join(ROLES)}, not {role!r}")
    label = table.get("button_label", "Sign in with single sign-on")
    if not isinstance(label, str) or not label.strip() or len(label) > 60:
        raise ConfigError(f"{FILE}: web.sso.button_label must be a short piece of text")
    name = table["client_secret_env"].strip()
    secret = env.get(name, "")
    if not secret:
        raise ConfigError(f"single sign-on needs the client secret in the environment variable {name}, "
                          f"which is not set (web.sso.client_secret_env in {FILE})")
    return SSOSettings(issuer=issuer, client_id=table["client_id"].strip(), client_secret=secret,
                       client_secret_env=name,
                       allowed_domains=tuple(d.strip().lower().lstrip("@") for d in domains if d.strip()),
                       default_role=role, button_label=label.strip())


def _b64url(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode()


def _unb64url(text: str) -> bytes:
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


def jwt_claims(token: str) -> dict:
    """The payload of a JWT, without checking its signature. See the module note for why this is safe here."""
    try:
        _, payload, _ = token.split(".")
        claims = json.loads(_unb64url(payload))
    except (ValueError, TypeError):
        raise SSOError("The sign-in provider sent an id_token the app cannot read.") from None
    if not isinstance(claims, dict):
        raise SSOError("The sign-in provider sent an id_token the app cannot read.")
    return claims


def verified(claims: dict) -> bool:
    """email_verified may come as true or "true". Microsoft Entra ID sends xms_edov instead, when asked."""
    for key in ("email_verified", "xms_edov"):
        if claims.get(key) is True or str(claims.get(key)).lower() == "true":
            return True
    return False


class SSO:
    """One OpenID Connect provider. Keeps the flows in progress in memory."""

    def __init__(self, settings: SSOSettings, clock=time.time):
        self.settings = settings
        self.clock = clock
        self._flows: dict[str, dict] = {}
        self._lock = threading.Lock()
        self._meta: dict | None = None
        self._meta_at = 0.0

    # ------------------------------------------------------------ provider calls

    def _call(self, req: urllib.request.Request) -> dict:
        try:
            with urllib.request.urlopen(req, timeout=HTTP_TIMEOUT_S) as r:
                body = r.read(1_000_000)
        except urllib.error.HTTPError as err:
            try:
                data = json.loads(err.read(100_000) or b"{}")
            except ValueError:
                data = {}
            reason = data.get("error_description") or data.get("error") if isinstance(data, dict) else ""
            raise SSOError("The sign-in provider refused the request" + (f": {str(reason)[:200]}" if reason else ".")
                           ) from None
        except (urllib.error.URLError, OSError):
            raise SSOError("The app could not reach the sign-in provider. Try again later.") from None
        try:
            data = json.loads(body)
        except ValueError:
            raise SSOError("The sign-in provider sent an answer the app cannot read.") from None
        if not isinstance(data, dict):
            raise SSOError("The sign-in provider sent an answer the app cannot read.")
        return data

    def metadata(self) -> dict:
        """The discovery document, kept for an hour."""
        if self._meta and self.clock() - self._meta_at < DISCOVERY_S:
            return self._meta
        issuer = self.settings.issuer
        meta = self._call(urllib.request.Request(issuer + "/.well-known/openid-configuration",
                                                 headers={"Accept": "application/json"}))
        if str(meta.get("issuer", "")).rstrip("/") != issuer:
            raise SSOError("The sign-in provider's discovery document names another issuer. Check web.sso.issuer.")
        for key in ("authorization_endpoint", "token_endpoint", "userinfo_endpoint"):
            url = meta.get(key)
            ok = isinstance(url, str) and (urlsplit(url).scheme == "https" or (_local(issuer) and _local(url)))
            if not ok:
                raise SSOError(f"The sign-in provider's discovery document has no usable {key}.")
        self._meta, self._meta_at = meta, self.clock()
        return meta

    # ------------------------------------------------------------ the flow

    def start(self, redirect_uri: str, nxt: str) -> tuple[str, str]:
        """Begin a sign-in. Returns the provider URL to send the browser to, and the state for the cookie."""
        meta = self.metadata()
        state, nonce, verifier = secrets.token_urlsafe(32), secrets.token_urlsafe(32), secrets.token_urlsafe(48)
        now = self.clock()
        with self._lock:
            for k in [k for k, f in self._flows.items() if now - f["at"] > FLOW_S]:
                del self._flows[k]
            while len(self._flows) >= MAX_FLOWS:
                del self._flows[next(iter(self._flows))]
            self._flows[state] = {"nonce": nonce, "verifier": verifier, "next": nxt, "redirect_uri": redirect_uri,
                                  "at": now}
        challenge = _b64url(hashlib.sha256(verifier.encode()).digest())
        query = urlencode({"response_type": "code", "client_id": self.settings.client_id, "redirect_uri": redirect_uri,
                           "scope": "openid email profile", "state": state, "nonce": nonce,
                           "code_challenge": challenge, "code_challenge_method": "S256"})
        url = meta["authorization_endpoint"]
        return url + ("&" if "?" in url else "?") + query, state

    def take(self, state: str, cookie_state: str) -> dict:
        """The flow for this state, used once. The state must match the cookie of the browser that started it."""
        if not state or not cookie_state or not secrets.compare_digest(state, cookie_state):
            raise SSOError("This sign-in did not start in this browser. Start again.")
        with self._lock:
            flow = self._flows.pop(state, None)
        if flow is None:
            raise SSOError("This sign-in link was already used or is not known. Start again.")
        if self.clock() - flow["at"] > FLOW_S:
            raise SSOError("The sign-in took more than ten minutes. Start again.")
        return flow

    def finish(self, flow: dict, code: str) -> dict:
        """Trade the code for tokens and return the person's claims: sub, email, email_verified, name."""
        if not code:
            raise SSOError("The sign-in provider sent no code. Start again.")
        meta, s = self.metadata(), self.settings
        form = {"grant_type": "authorization_code", "code": code, "redirect_uri": flow["redirect_uri"],
                "code_verifier": flow["verifier"]}
        headers = {"Accept": "application/json", "Content-Type": "application/x-www-form-urlencoded"}
        methods = meta.get("token_endpoint_auth_methods_supported") or ["client_secret_basic"]
        if "client_secret_basic" in methods:
            pair = f"{quote(s.client_id, safe='')}:{quote(s.client_secret, safe='')}"
            headers["Authorization"] = "Basic " + base64.b64encode(pair.encode()).decode()
        elif "client_secret_post" in methods:
            form |= {"client_id": s.client_id, "client_secret": s.client_secret}
        else:
            raise SSOError("The sign-in provider takes no client secret at its token endpoint. "
                           "Use client_secret_basic or client_secret_post.")
        tokens = self._call(urllib.request.Request(meta["token_endpoint"], data=urlencode(form).encode(),
                                                   headers=headers, method="POST"))
        access, id_token = tokens.get("access_token"), tokens.get("id_token")
        if not isinstance(access, str) or not isinstance(id_token, str):
            raise SSOError("The sign-in provider sent no access_token or id_token.")
        claims = self.check_id_token(jwt_claims(id_token), flow["nonce"])
        info = self._call(urllib.request.Request(meta["userinfo_endpoint"], headers={
            "Accept": "application/json", "Authorization": f"Bearer {access}"}))
        if info.get("sub") != claims["sub"]:
            raise SSOError("The sign-in provider's userinfo answer is for another person.")
        return claims | info

    def check_id_token(self, claims: dict, nonce: str) -> dict:
        s = self.settings
        if str(claims.get("iss", "")).rstrip("/") != s.issuer:
            raise SSOError("The id_token comes from another issuer.")
        aud = claims.get("aud")
        auds = aud if isinstance(aud, list) else [aud]
        if s.client_id not in auds or (len(auds) > 1 and claims.get("azp") != s.client_id):
            raise SSOError("The id_token was made for another app.")
        exp = claims.get("exp")
        if not isinstance(exp, (int, float)) or exp + LEEWAY_S < self.clock():
            raise SSOError("The id_token has expired. Start again.")
        if not isinstance(claims.get("nonce"), str) or not secrets.compare_digest(claims["nonce"], nonce):
            raise SSOError("The id_token does not belong to this sign-in. Start again.")
        if not isinstance(claims.get("sub"), str) or not claims["sub"]:
            raise SSOError("The id_token names no person.")
        return claims

    def allowed(self, email: str) -> bool:
        domain = email.rsplit("@", 1)[-1].lower() if "@" in email else ""
        return bool(domain) and domain in self.settings.allowed_domains

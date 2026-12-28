"""Opening the connection. Problems are reported in plain words and never include the user name or password."""

from __future__ import annotations

import re
from urllib.parse import parse_qsl, urlsplit

import certifi
from pymongo import MongoClient
from pymongo.errors import (
    BulkWriteError,
    ConfigurationError,
    InvalidURI,
    OperationFailure,
    PyMongoError,
    ServerSelectionTimeoutError,
)

LOCAL = {"localhost", "127.0.0.1", "::1"}
_UNSAFE = {"tlsinsecure", "tlsallowinvalidcertificates", "tlsallowinvalidhostnames"}


class MongoProblem(RuntimeError):
    """The message is written for the user."""


def scrub(text: str) -> str:
    """Remove anything that looks like a login from a message."""
    return re.sub(r"(mongodb(?:\+srv)?://)[^@\s/]*@", r"\1", text)


def check_uri(uri: str) -> str:
    """The connection string, or a MongoProblem that says what is wrong with it."""
    uri = uri.strip().strip("\"'")
    if re.match(r"(al|pa)-[\w-]{20,}$", uri):
        raise MongoProblem(
            "This is a model API key, not a connection string. It belongs in VOYAGE_API_KEY. "
            "The connection string starts with mongodb+srv:// and comes from Connect > Drivers in Atlas."
        )
    if not re.match(r"mongodb(\+srv)?://", uri):
        raise MongoProblem("A MongoDB connection string starts with mongodb+srv:// or mongodb://.")
    if re.search(r"<[^>@]*>", uri):
        raise MongoProblem("Replace <db_password> in the connection string with your database user's password.")
    options = {k.lower(): v.lower() for k, v in parse_qsl(urlsplit(uri).query)}
    if any(options.get(k) == "true" for k in _UNSAFE):
        raise MongoProblem("The connection string turns off certificate checks. Remove that option.")
    if not is_local(uri) and "false" in (options.get("tls"), options.get("ssl")):
        raise MongoProblem("The connection string turns off encryption. Remove tls=false.")
    return uri


def hosts(uri: str) -> list[str]:
    netloc = uri.split("://", 1)[1].split("/", 1)[0].split("?", 1)[0].rsplit("@", 1)[-1]
    return [re.sub(r":\d+$", "", h).strip("[]").lower() for h in netloc.split(",")]


def is_local(uri: str) -> bool:
    return not uri.startswith("mongodb+srv://") and all(h in LOCAL for h in hosts(uri))


def open_client(uri: str, wait_ms: int = 10_000) -> MongoClient:
    """A client that has reached the server and signed in."""
    uri = check_uri(uri)
    secure = {} if is_local(uri) else {"tls": True}
    if (secure or "tls=true" in uri.lower()) and "tlscafile" not in uri.lower():
        secure["tlsCAFile"] = certifi.where()
    client = None
    try:
        client = MongoClient(
            uri,
            appname="career-agent",
            tz_aware=True,
            maxPoolSize=5,
            serverSelectionTimeoutMS=wait_ms,
            connectTimeoutMS=wait_ms,
            socketTimeoutMS=60_000,
            **secure,
        )
        client.admin.command("ping")
        return client
    except (PyMongoError, ValueError) as exc:
        if client:
            client.close()
        raise MongoProblem(explain(exc)) from None  # the original message can contain the login


def explain(exc: Exception) -> str:
    if isinstance(exc, MongoProblem):
        return str(exc)
    if isinstance(exc, InvalidURI) and "escape" in str(exc).lower():
        return "The user name or password has a special character. Write it percent-encoded, for example @ as %40."
    if isinstance(exc, InvalidURI):
        return "The connection string is not complete. Copy it again from Connect > Drivers in Atlas."
    if isinstance(exc, ConfigurationError):
        return "The address in the connection string was not found. Copy it again from Atlas, and check your internet connection."
    if isinstance(exc, ServerSelectionTimeoutError) and "certificate" in str(exc).lower():
        return "The server's certificate could not be verified, so the connection was refused."
    if isinstance(exc, ServerSelectionTimeoutError):
        return (
            "MongoDB did not answer. In Atlas, check that the cluster is running and that Network Access "
            "allows this computer's IP address."
        )
    if isinstance(exc, BulkWriteError):
        codes = sorted({str(e.get("code")) for e in exc.details.get("writeErrors", [])})
        return f"MongoDB refused some records (code {', '.join(codes) or 'unknown'}). They will be tried again."
    if isinstance(exc, OperationFailure) and exc.code in (18, 8000):
        return "MongoDB did not accept the user name or password."
    if isinstance(exc, OperationFailure) and exc.code == 13:
        return "This database user may not write here. In Atlas, give it the role “Read and write to any database”."
    if isinstance(exc, PyMongoError):
        return f"The connection to MongoDB was interrupted ({type(exc).__name__}). The app will try again."
    return scrub(str(exc))

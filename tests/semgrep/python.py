# Test cases for src/vibekill/rules/python.yaml. This file is scanned by semgrep, never run.
# "ruleid: X" means the next line must be flagged by rule X; "ok: X" means it must not be.
import asyncio
import logging
import time

import jwt
import requests

logger = logging.getLogger(__name__)


def log_cases(token, access_token, max_tokens, token_count, password, password_policy, request):
    # ruleid: vibekill-log-sensitive-value
    logger.info(f"login with {token}")
    # ruleid: vibekill-log-sensitive-value
    logger.debug("got %s", access_token)
    # ruleid: vibekill-log-sensitive-value
    logger.error("bad password: %s", password)
    # ruleid: vibekill-log-sensitive-value
    logging.warning("key={}".format(request.api_key))
    # ok: vibekill-log-sensitive-value
    logger.info(f"used {token_count} tokens")
    # ok: vibekill-log-sensitive-value
    logger.info("limit %s", max_tokens)
    # ok: vibekill-log-sensitive-value
    logger.info("policy %s", password_policy)
    # ok: vibekill-log-sensitive-value
    logger.info("starting up")
    # ok: vibekill-log-sensitive-value
    print(f"token {token}")


def a(x=[]):
    # ruleid: vibekill-mutable-default-argument
    x.append(1)
    return x


def b(x, y={}):
    # ruleid: vibekill-mutable-default-argument
    y["k"] = 1
    return y


def c(x=set()):
    # ruleid: vibekill-mutable-default-argument
    x.add(1)


def d(items=[1, 2]):
    # ruleid: vibekill-mutable-default-argument
    items += [3]


def e(options={}):
    # ok: vibekill-mutable-default-argument
    return client.get(options=options)


def f(x=None):
    x = x or []
    # ok: vibekill-mutable-default-argument
    x.append(1)
    return x


def g(x=[]):
    y = []
    # ok: vibekill-mutable-default-argument
    y.append(1)
    return list(x) + y


def h(x=()):
    # ok: vibekill-mutable-default-argument
    return list(x)


async def handler():
    # ruleid: vibekill-sleep-in-async
    time.sleep(1)
    # ok: vibekill-sleep-in-async
    await asyncio.sleep(1)
    # ruleid: vibekill-blocking-request-in-async
    requests.get("https://example.com")
    # ok: vibekill-blocking-request-in-async
    await client.get("https://example.com")


def plain():
    # ok: vibekill-sleep-in-async
    time.sleep(1)
    # ok: vibekill-blocking-request-in-async
    requests.get("https://example.com")


async def outer():
    def inner():
        # ok: vibekill-sleep-in-async
        time.sleep(1)

    return inner


def sql_cases(cur, name, uid):
    # ruleid: vibekill-sql-built-from-text
    cur.execute(f"SELECT * FROM users WHERE name = '{name}'")
    # ruleid: vibekill-sql-built-from-text
    cur.execute("SELECT * FROM users WHERE id = %s" % uid)
    # ruleid: vibekill-sql-built-from-text
    cur.execute("SELECT * FROM users WHERE id = {}".format(uid))
    # ruleid: vibekill-sql-built-from-text
    cur.execute("SELECT * FROM users WHERE name = '" + name + "'")
    # ok: vibekill-sql-built-from-text
    cur.execute("SELECT * FROM users WHERE name = %s", (name,))
    # ok: vibekill-sql-built-from-text
    cur.execute("SELECT 1")
    # ok: vibekill-sql-built-from-text
    cur.execute(f"SELECT 1")


def jwt_cases(token, key):
    # ruleid: vibekill-jwt-signature-not-checked
    jwt.decode(token, key, verify=False)
    # ruleid: vibekill-jwt-signature-not-checked
    jwt.decode(token, options={"verify_signature": False})
    # ok: vibekill-jwt-signature-not-checked
    jwt.decode(token, key, algorithms=["HS256"])
    # ok: vibekill-jwt-signature-not-checked
    jwt.decode(token, key, algorithms=["HS256"], options={"verify_exp": False})


def cors_cases(app, CORSMiddleware):
    # ruleid: vibekill-cors-allow-all-with-credentials
    app.add_middleware(CORSMiddleware, allow_origins=["*"], allow_credentials=True)
    # ok: vibekill-cors-allow-all-with-credentials
    app.add_middleware(CORSMiddleware, allow_origins=["https://a.example"], allow_credentials=True)
    # ok: vibekill-cors-allow-all-with-credentials
    app.add_middleware(CORSMiddleware, allow_origins=["*"], allow_credentials=False)
    # ok: vibekill-cors-allow-all-with-credentials
    app.add_middleware(CORSMiddleware, allow_origins=["*"])

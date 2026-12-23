"""Key page: people log in with LDAP and get their own API key."""
import html, json, os, secrets, ssl, sys, threading, time
import urllib.error, urllib.parse, urllib.request
import uvicorn
from fastapi import Cookie, FastAPI, Form, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from ldap3 import SUBTREE, Connection, Server, Tls
from ldap3.core.exceptions import LDAPBindError, LDAPException, LDAPOperationResult
from ldap3.utils.conv import escape_filter_chars

E = os.environ
MODEL, HOST, NAME = E["MODEL"], E["LLM_HOST"], E["LDAP_NAME_ATTR"]
SESSION_SECONDS, CHECK_SECONDS = 900, 900

# ---------- LiteLLM ----------
def api(path, body=None):
    req = urllib.request.Request(
        E["LITELLM_URL"] + path, data=json.dumps(body).encode() if body else None,
        headers={"Authorization": "Bearer " + E["LITELLM_MASTER_KEY"],
                 "Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=30) as r:
        return json.load(r)

def get_user(name):
    try:
        return api("/user/info?user_id=" + urllib.parse.quote(name))
    except urllib.error.HTTPError as err:
        if err.code == 404:
            return None
        raise

def new_key(name, mail):
    user = get_user(name)
    if user is None:
        api("/user/new", {
            "user_id": name, "user_email": mail, "user_role": "internal_user",
            "auto_create_key": False, "models": [MODEL],
            "metadata": {"source": "ldap"}, "rpm_limit": int(E["RPM"]),
            "tpm_limit": int(E["TPM"]), "max_parallel_requests": int(E["PARALLEL"])})
    elif ((user.get("user_info") or {}).get("metadata") or {}).get("source") != "ldap":
        raise PermissionError(name)      # never take over an account made by hand
    alias = "portal-" + name
    try:
        api("/key/delete", {"key_aliases": [alias]})
    except urllib.error.HTTPError as err:
        if err.code != 404:              # 404 means there was no old key
            raise
    return api("/key/generate", {
        "user_id": name, "key_alias": alias, "key_type": "llm_api",
        "models": [MODEL], "duration": E["KEY_DAYS"] + "d"})["key"]

# ---------- LDAP ----------
def ldap_connect(dn, password):
    tls = Tls(validate=ssl.CERT_REQUIRED, ca_certs_file=E["LDAP_CA_FILE"])
    server = Server(E["LDAP_URL"], tls=tls, connect_timeout=10)
    conn = Connection(server, dn, password, raise_exceptions=True, receive_timeout=20)
    if E["LDAP_URL"].startswith("ldap://"):
        conn.start_tls()                 # never send a password unencrypted
    conn.bind()
    return conn

def ldap_people(only=None):
    """Return {login name: (dn, email)} for people in the allowed group."""
    flt = E["LDAP_FILTER"]
    if only is not None:
        flt = f"(&{flt}({NAME}={escape_filter_chars(only)}))"
    first = lambda v: (v[0] if v else None) if isinstance(v, list) else v
    conn = ldap_connect(E["LDAP_BIND_DN"], E["LDAP_BIND_PASSWORD"])
    try:
        found = {}
        for item in conn.extend.standard.paged_search(
                E["LDAP_USER_BASE"], flt, SUBTREE, attributes=[NAME, "mail"],
                paged_size=500, generator=True):
            if item["type"] == "searchResEntry" and first(item["attributes"].get(NAME)):
                a = item["attributes"]
                found[first(a[NAME]).lower()] = (item["dn"], first(a.get("mail")) or None)
        return found
    finally:
        conn.unbind()

def check_login(name, password):
    """Return the person's email if name, password and group are right, else False."""
    if not name or not password:         # LDAP accepts empty passwords; we do not
        return False
    person = ldap_people(name).get(name)
    if not person:
        return False
    try:
        ldap_connect(person[0], password).unbind()
    except (LDAPBindError, LDAPOperationResult):
        return False
    return person[1] or ""

# ---------- Remove people who left the group ----------
def remove_leavers():
    ours, page = set(), 1
    while True:
        r = api(f"/user/list?page={page}&page_size=100")
        ours |= {u["user_id"] for u in r["users"]
                 if (u.get("metadata") or {}).get("source") == "ldap"}
        if page >= r["total_pages"]:
            break
        page += 1
    if not ours:
        return
    allowed = ldap_people()
    leave = sorted(ours - set(allowed))
    if leave and (not allowed or len(leave) > max(5, len(ours) // 4)):
        print("STOPPED: too many people to remove. Check the LDAP settings.", leave)
        return
    for name in leave:                   # this also deletes their keys
        api("/user/delete", {"user_ids": [name]})
        print("removed", name)

def leaver_loop():
    while True:
        try:
            remove_leavers()
        except Exception as err:
            print("leaver check failed, will retry:", repr(err))
        time.sleep(CHECK_SECONDS)

# ---------- Web page ----------
app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
sessions, failures, lock = {}, {}, threading.Lock()

CSS = """body{font:16px/1.5 system-ui,sans-serif;background:#eef2f6;color:#1b2530;margin:0;padding:6vh 16px}
main{max-width:460px;margin:auto;background:#fff;border:1px solid #d5dde5;border-radius:10px;padding:28px}
h1{font-size:22px;margin:0 0 4px}p{margin:8px 0}label{display:block;margin:14px 0 4px;font-weight:600}
input{width:100%;box-sizing:border-box;padding:10px;font:inherit;border:1px solid #8796a5;border-radius:6px}
button{margin-top:18px;padding:10px 18px;font:inherit;font-weight:600;color:#fff;background:#14508c;border:0;border-radius:6px;cursor:pointer}
button.quiet{background:none;color:#14508c;padding:10px 4px}.err{background:#fdecea;color:#8c1d14;padding:10px 12px;border-radius:6px}
.key,pre{font:14px/1.5 ui-monospace,monospace;background:#f1f4f7;border-radius:6px;padding:12px;overflow-wrap:anywhere;white-space:pre-wrap}
dt{font-weight:600;margin-top:10px}dd{margin:0;overflow-wrap:anywhere}"""

def page(title, body, status=200):
    nonce = secrets.token_urlsafe(12)
    return HTMLResponse(
        f'<!doctype html><html lang="en"><meta charset="utf-8"><meta name="viewport" '
        f'content="width=device-width"><title>{title}</title><style nonce="{nonce}">{CSS}'
        f'</style><main>{body.replace("NONCE", nonce)}</main></html>', status, {
            "Cache-Control": "no-store", "X-Frame-Options": "DENY",
            "Referrer-Policy": "same-origin", "Content-Security-Policy":
            f"default-src 'none'; style-src 'nonce-{nonce}'; script-src 'nonce-{nonce}'; "
            "form-action 'self'; frame-ancestors 'none'; base-uri 'none'"})

def login_page(error="", status=200):
    err = f'<p class="err" role="alert">{error}</p>' if error else ""
    return page("AI key login", f"""<h1>Get your AI key</h1>
<p>Log in with your company username and password.</p>{err}
<form method="post" action="/login"><label for="u">Username</label>
<input id="u" name="username" autocomplete="username" autocapitalize="none" required autofocus>
<label for="p">Password</label>
<input id="p" name="password" type="password" autocomplete="current-password" required>
<button>Log in</button></form>""", status)

LOGOUT = '<form method="post" action="/logout"><button class="quiet">Log out</button></form>'

def who(sid):
    with lock:
        s = sessions.get(sid or "")
        return s if s and s[2] > time.time() else None

def same_site(request):                  # refuse forms sent from other websites
    origin = request.headers.get("origin")
    return origin is None or urllib.parse.urlsplit(origin).netloc == HOST

@app.get("/healthz")
def healthz():
    return {"ok": True}

@app.get("/")
def home(sid: str | None = Cookie(None)):
    s = who(sid)
    if not s:
        return login_page()
    try:
        keys = (get_user(s[0]) or {}).get("keys") or []
    except Exception as err:
        print("LiteLLM error:", repr(err))
        return page("Try again", "<h1>The AI server is not ready</h1><p>Please try again in a few minutes.</p>", 503)
    mine = [k for k in keys if k.get("key_alias") == "portal-" + s[0]]
    if mine:
        until = html.escape(str(mine[0].get("expires") or "")[:10])
        text = (f"<p>You already have a key. It works until <b>{until}</b>.</p>"
                "<p>Lost it? Make a new one. The old key will stop working at once.</p>")
        label = "Replace my key"
    else:
        text, label = "<p>You do not have a key yet.</p>", "Create my key"
    return page("Your AI key", f"""<h1>Hello, {html.escape(s[0])}</h1>{text}
<form method="post" action="/key"><button>{label}</button></form>{LOGOUT}""")

@app.post("/login")
def login(request: Request, username: str = Form(""), password: str = Form("")):
    if not same_site(request):
        return login_page("Please log in from this page.", 403)
    name, now = username.strip().lower()[:256], time.time()
    with lock:
        recent = [t for t in failures.get(name, []) if now - t < 300]
        if len(recent) >= 5:
            return login_page("Too many tries. Please wait 5 minutes.", 429)
    try:
        mail = check_login(name, password)
    except LDAPException as err:
        print("LDAP error:", repr(err))
        return login_page("The login server is not answering. Please try again later.", 503)
    with lock:
        if mail is False:
            for old in [n for n, t in failures.items() if now - t[-1] > 300]:
                del failures[old]
            failures[name] = recent + [now]
        else:
            failures.pop(name, None)
            for old in [k for k, v in sessions.items() if v[2] < now]:
                del sessions[old]
            sid = secrets.token_urlsafe(32)
            sessions[sid] = (name, mail or None, now + SESSION_SECONDS)
    if mail is False:
        return login_page("Wrong username or password, or you are not in the AI users group.", 401)
    out = RedirectResponse("/", 303)
    out.set_cookie("sid", sid, max_age=SESSION_SECONDS, secure=True, httponly=True, samesite="strict")
    return out

@app.post("/key")
def make_key(request: Request, sid: str | None = Cookie(None)):
    s = who(sid)
    if not s or not same_site(request):
        return RedirectResponse("/", 303)
    try:
        if s[0] not in ldap_people(s[0]):    # still in the group?
            return login_page("You are not in the AI users group any more.", 403)
        key = new_key(s[0], s[1])
    except PermissionError:
        return page("Ask your admin", "<h1>Please ask your admin</h1><p>An account with your name was made by hand.</p>", 409)
    except Exception as err:
        print("key error for", s[0], repr(err))
        return page("Try again", "<h1>That did not work</h1><p>Please try again in a few minutes.</p>", 503)
    print("new key for", s[0])
    return page("Your AI key", f"""<h1>Your new key</h1>
<p>Copy it now. <b>It is shown only once.</b> Do not share it.</p>
<div class="key" id="k">{html.escape(key)}</div><button id="c" type="button">Copy key</button>
<dl><dt>Address</dt><dd>https://{html.escape(HOST)}/v1</dd><dt>Model name</dt><dd>{html.escape(MODEL)}</dd>
<dt>Works for</dt><dd>{html.escape(E["KEY_DAYS"])} days</dd></dl>{LOGOUT}
<script nonce="NONCE">document.getElementById("c").onclick=async e=>{{
await navigator.clipboard.writeText(document.getElementById("k").textContent);e.target.textContent="Copied"}}</script>""")

@app.post("/logout")
def logout(sid: str | None = Cookie(None)):
    with lock:
        sessions.pop(sid or "", None)
    out = RedirectResponse("/", 303)
    out.delete_cookie("sid")
    return out

if __name__ == "__main__":
    if "--check" in sys.argv:            # used by setup.sh to test LDAP
        people = sorted(ldap_people())
        print(f"LDAP works. {len(people)} people may log in:", ", ".join(people[:20]))
        sys.exit(0 if people else "Nobody matches. Check LDAP_FILTER and LDAP_USER_BASE.")
    threading.Thread(target=leaver_loop, daemon=True).start()
    uvicorn.run(app, host="0.0.0.0", port=8080, access_log=False)

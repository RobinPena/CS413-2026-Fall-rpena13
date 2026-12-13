"""The checks the deployment bonus lists, made through a site's public address.

    python -m MySolution.tests.public_checks https://ADDRESS before STATEFILE
    (restart the deployment)
    python -m MySolution.tests.public_checks https://ADDRESS after STATEFILE

Not a unit test: it talks to a deployed site and is run by hand, from
assigns/10/. "before" registers two throwaway accounts with random passwords,
signs in, and checks an authenticated operation, a request without a session,
a cross-account lookup, and requests that fail the CSRF checks. "after" signs
in again and reads back what was saved. STATEFILE keeps the two accounts
between the phases. It holds their passwords, so put it in a temporary folder
and delete it afterwards. Nothing secret is printed. The accounts stay on the
site until an operator removes them (README.md, "Accounts").
"""
import json, secrets, sys, urllib.request
from .process_support import SiteClient
if len(sys.argv) != 4 or sys.argv[2] not in ("before", "after"):
    sys.exit(__doc__)
URL, phase, state_path = sys.argv[1], sys.argv[2], sys.argv[3]
def show(name, ok, detail=""): print(f"{'PASS' if ok else 'FAIL'}  {name}  {detail}")
if phase == "before":
    tag = secrets.token_hex(3)
    state = {"a": f"check-a-{tag}", "b": f"check-b-{tag}", "pa": secrets.token_urlsafe(24), "pb": secrets.token_urlsafe(24)}
    page = urllib.request.urlopen(URL + "/", timeout=30)
    show("the portal loads over HTTPS", page.status == 200 and URL.startswith("https://") and b"signin-form" in page.read())
    a, b = SiteClient(URL), SiteClient(URL)
    for client, user, password in ((a, state["a"], state["pa"]), (b, state["b"], state["pb"])):
        client.fetch_token()
        status, body, _ = client.request("POST", "/auth/register", {"username": user, "password": password})
        show(f"registration of a test account", status == 200 and body["status"] == "received", f"HTTP {status}")
        status, body = client.sign_in(user, password)
        show(f"sign-in", status == 200 and body["account"]["username"] == user, f"HTTP {status}")
    cookie = next(c for c in a.jar if "session" in c.name)
    show("the session cookie is Secure, HttpOnly and __Host- prefixed",
         cookie.secure and cookie.name == "__Host-lambda_studio_session" and cookie.has_nonstandard_attr("HttpOnly"), cookie.name)
    status, body, headers = a.request("POST", "/programs", {"name": "public check", "source": "6 * 7"})
    show("an authenticated library operation succeeds", status == 201 and headers["ETag"] == '"1"', f"HTTP {status}")
    state["program"] = body["program"]["id"]
    status, body, _ = SiteClient(URL).request("GET", "/programs")
    show("an unauthenticated API request is rejected", status == 401 and body["error"]["code"] == "authentication_required", f"HTTP {status}")
    status, body, _ = b.request("GET", f"/programs/{state['program']}")
    show("a cross-account lookup returns not found", status == 404 and body["error"]["code"] == "record_not_found", f"HTTP {status}")
    status, body, _ = b.request("DELETE", f"/programs/{state['program']}", if_match='"1"')
    show("a cross-account delete returns not found", status == 404, f"HTTP {status}")
    token, a.token = a.token, None
    status, body, _ = a.request("DELETE", f"/programs/{state['program']}", if_match='"1"')
    show("a mutation without the CSRF token is rejected", status == 403 and body["error"]["check"] == "token", f"HTTP {status}")
    a.token, a.url_real = token, a.url
    request = urllib.request.Request(f"{URL}/api/v1/programs/{state['program']}", method="DELETE",
        headers={"Origin": "https://elsewhere.example", "X-CSRF-Token": token, "If-Match": '"1"',
                 "Cookie": f"{cookie.name}={cookie.value}"})
    try: urllib.request.urlopen(request, timeout=30); status = 204
    except urllib.error.HTTPError as e: status, body = e.code, json.loads(e.read())
    show("a mutation from another origin is rejected", status == 403 and body["error"]["check"] == "origin", f"HTTP {status}")
    status, body, _ = a.request("GET", f"/programs/{state['program']}")
    show("the program is untouched", status == 200 and body["program"]["revision"] == 1, f"HTTP {status}")
    rpc = urllib.request.Request(URL + "/rpc", data=json.dumps({"jsonrpc": "2.0", "method": "lambda.interpret", "params": {"source": "6 * 7"}, "id": 1}).encode(),
                                 headers={"Content-Type": "application/json"})
    result = json.loads(urllib.request.urlopen(rpc, timeout=30).read())["result"]
    show("LAMBDA3 runs a program for a guest", result == {"type": "sint", "value": "42"}, str(result))
    json.dump(state, open(state_path, "w"))
else:
    state = json.load(open(state_path))
    a = SiteClient(URL)
    status, body = a.sign_in(state["a"], state["pa"])
    show("sign-in after the restart", status == 200, f"HTTP {status}")
    status, body, _ = a.request("GET", f"/programs/{state['program']}")
    show("saved data remains after a deployment restart", status == 200 and body["program"]["source"] == "6 * 7", f"HTTP {status}")

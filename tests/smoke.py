"""Только для одноразового чистого стенда. Проверка архива и замены кабинета."""
import base64
import http.client
import json
from pathlib import Path
import socket
import ssl
import subprocess
import sys
from urllib.parse import parse_qs, urlsplit

GEO = "geo-alpha.localhost"
AGENT = "agent-alpha.localhost"
PORT = 9443


def command(*args):
    subprocess.run([sys.executable, "scripts/node.py", *args], check=True)


def client():
    context = ssl.create_default_context(cafile=".local/root.crt")
    cookies = {}

    def send(host, path, status=200, data=None, mime="application/json"):
        conn = http.client.HTTPSConnection(host, PORT, context=context, timeout=30)
        conn.sock = context.wrap_socket(socket.create_connection(("127.0.0.1", PORT), timeout=30),
                                        server_hostname=host)
        jar = cookies.setdefault(host, {})
        headers = {"Cookie": "; ".join(k + "=" + v for k, v in jar.items())}
        if data is not None:
            headers.update({"Origin": f"https://{host}:{PORT}", "Content-Type": mime})
            if isinstance(data, dict):
                data = json.dumps(data)
        conn.request("GET" if data is None else "POST", path, data, headers)
        res = conn.getresponse()
        body = res.read()
        conn.close()
        if res.status != status:
            raise RuntimeError(f"{host}: HTTP {res.status}, ожидался {status}")
        for cookie in res.headers.get_all("Set-Cookie", []):
            key, value = cookie.split(";")[0].split("=", 1)
            jar[key] = value
        if status == 302:
            return urlsplit(res.headers["Location"])
        return json.loads(body) if "application/json" in res.headers.get("Content-Type", "") else body

    return send


def login(send):
    agent = f"https://{AGENT}:{PORT}"
    assert send(GEO, "/api/v1/session/agents")["items"][0]["url"] == agent
    did = send(AGENT, "/api/agents")["items"][0]["did"]
    send(AGENT, "/api/auth/login", data={"did": did, "password": Path(".local/password").read_text().strip()})
    link = urlsplit(send(GEO, "/auth/start", data={"agent": agent})["url"])
    assert link.hostname == AGENT and link.port == PORT
    result = send(AGENT, link.path + "?" + link.query, 302)
    assert result.hostname == GEO and result.port == PORT and result.fragment.startswith("a=")
    proof = json.loads(base64.urlsafe_b64decode(result.fragment[2:] + "==="))
    send(GEO, "/api/geocontext/viewer/session", 204,
         {"state": parse_qs(result.query)["state"][0], "assertion": proof})
    assert send(GEO, "/api/auth/me")["subject"] == did
    assert send(GEO, "/api/v1/session")["demo"] is False


def main(frontend):
    command("install")
    send = client()
    login(send)
    identity = send(GEO, "/api/auth/me")
    content = b"GeoContext release check"
    form = (b'--BOUNDARY\r\nContent-Disposition: form-data; name="file"; filename="alpha.txt"\r\n'
            b"Content-Type: text/plain\r\n\r\n" + content + b"\r\n--BOUNDARY--\r\n")
    key = send(GEO, "/api/documents/", 202, form, "multipart/form-data; boundary=BOUNDARY")["revision"]["key"]
    path = f"/api/documents/{key['id']}/{key['version']}/content"

    def check():
        assert b"<html" in send(GEO, "/").lower()
        assert send(GEO, "/api/auth/me") == identity
        assert send(GEO, path) == content

    check()
    command("stop")
    command("start")
    check()
    command("frontend", frontend)
    check()
    command("rollback")
    check()
    command("stop")


if __name__ == "__main__":
    main(sys.argv[1])

"""Сценарий чистой установки альфа-узла. Требует одноразовое окружение и openssl."""
import base64
import hashlib
import http.client
import json
from pathlib import Path
import socket
import ssl
import subprocess
import sys
import tempfile
import time
from urllib.parse import parse_qs, urlsplit
import uuid

GEO = "geo-alpha.localhost"
PORT = 9443
AGENT = "https://valentinkuzichev.hub.cybercore-hub.ru"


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


def der_signature(der):
    index = 1
    length = der[index]
    index += 1
    if length & 0x80:
        size = length & 0x7f
        index += size
    values = []
    for _ in range(2):
        if der[index] != 0x02:
            raise ValueError("Некорректная подпись ECDSA")
        index += 1
        size = der[index]
        index += 1
        if size & 0x80:
            count = size & 0x7f
            size = int.from_bytes(der[index:index + count], "big")
            index += count
        values.append(int.from_bytes(der[index:index + size], "big"))
        index += size
    return b"".join(value.to_bytes(32, "big") for value in values)


def b64url(data):
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def login(send):
    with tempfile.TemporaryDirectory() as folder:
        key = Path(folder) / "agent.pem"
        subprocess.run(["openssl", "ecparam", "-name", "prime256v1", "-genkey", "-noout", "-out", str(key)],
                       check=True)
        public = subprocess.check_output(["openssl", "pkey", "-in", str(key), "-pubout", "-outform", "DER"])
        did = "did:cybercore:" + b64url(public)
        started = send(GEO, "/auth/start", data={"agent": AGENT})
        link = urlsplit(started["url"])
        query = parse_qs(link.query)
        if link.netloc != urlsplit(AGENT).netloc or query["path"][0] != "/api/geocontext/viewer/session":
            raise RuntimeError("Неожиданный адрес входа")
        state = parse_qs(urlsplit(query["url"][0]).query)["state"][0]
        timestamp = int(time.time())
        nonce = uuid.uuid4().hex
        payload = "\n".join((
            "VIEWER-ASSERTION/1",
            "aud=" + query["aud"][0],
            "subject=" + did,
            "expires=" + str(timestamp + 60),
            "principalPresent=true",
            "principalType=person",
        )).encode("utf-8")
        digest = hashlib.sha256(payload).hexdigest()
        canonical = "\n".join(("POST", query["path"][0], digest, str(timestamp), nonce)).encode("utf-8")
        der = subprocess.run(["openssl", "dgst", "-sha256", "-sign", str(key)],
                             input=canonical, check=True, capture_output=True).stdout
        assertion = {
            "agentDid": did,
            "timestamp": timestamp,
            "nonce": nonce,
            "signature": base64.b64encode(der_signature(der)).decode("ascii"),
            "payload": base64.b64encode(payload).decode("ascii"),
        }
        send(GEO, "/api/geocontext/viewer/session", 204, {"state": state, "assertion": assertion})
    if send(GEO, "/api/auth/me")["subject"] != did:
        raise RuntimeError("Вход не подтверждён")
    if send(GEO, "/api/v1/session")["demo"] is not False:
        raise RuntimeError("Ожидался реальный сеанс")


def main(frontend):
    command("install")
    if Path(".local/password").exists():
        raise RuntimeError("В установке без агента не должно быть пароля")
    send = client()
    send(GEO, "/api/v1/session", 401)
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

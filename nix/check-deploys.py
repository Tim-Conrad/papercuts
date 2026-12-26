import http.client
import os
import subprocess
import sys
import time

EPOCH = "Thu, 01 Jan 1970 00:00:01 GMT"
YEAR = "public, max-age=31536000, immutable"
CHANGED = [
    "/",
    "/index.html",
    "/other.html",
    "/sub/",
    "/sub/index.html",
    "/sw.js",
    "/files.json",
    "/a%20$b%22c.txt",
    "/Case.txt",
    "/%C3%84.txt",
    "/some/route",
]
faults = []


def expect(ok, text):
    if not ok:
        faults.append(text)


def ask(path, **headers):
    connection = http.client.HTTPConnection("127.0.0.1", 8000, timeout=5)
    connection.request("GET", path, headers={k.replace("_", "-"): v for k, v in headers.items()})
    answer = connection.getresponse()
    body = answer.read()
    connection.close()
    return answer.status, body, answer.headers


class Server:
    def __init__(self, command, **env):
        self.command, self.env = command, env

    def __enter__(self):
        self.process = subprocess.Popen([self.command], env={**os.environ, **self.env})
        for _ in range(150):
            try:
                if ask("/health")[0] == 200:
                    return self
            except OSError:
                time.sleep(0.1)
        self.process.kill()
        raise SystemExit(f"{self.command} did not answer on port 8000")

    def __exit__(self, *_):
        self.process.terminate()
        self.process.wait(10)


def condition(headers):
    known = {"If_None_Match": headers["ETag"], "If_Modified_Since": headers["Last-Modified"]}
    return {k: v for k, v in known.items() if v}


first, second = sys.argv[1:]
old = {}
with Server(first):
    for path in [*CHANGED, "/same.txt"]:
        for coding in ("identity", "gzip"):
            old[path, coding] = ask(path, Accept_Encoding=coding)
            expect(old[path, coding][0] == 200, f"{path}: {old[path, coding][0]} in the first build")

with Server(second):
    for (path, coding), (_, body, headers) in old.items():
        status, now, fresh = ask(path, Accept_Encoding=coding, **condition(headers))
        want = 304 if path == "/same.txt" else 200
        expect(
            status == want, f"{path} ({coding}): {status} for the ETag {headers['ETag']} of the first build, not {want}"
        )
        if want == 200:
            expect(now != body, f"{path} ({coding}): the body of the first build")
            again = ask(path, Accept_Encoding=coding, **condition(fresh))[0]
            expect(again == 304, f"{path} ({coding}): {again} for its own ETag {fresh['ETag']}, not 304")
        length = len(old[path, "identity"][1])
        kept = ask(path, If_None_Match=f'"1-{length:x}"', If_Modified_Since=EPOCH)[0]
        expect(kept == 200, f"{path}: {kept} for a page kept from a build before content ETags, not 200")
        expect(ask(path, If_Modified_Since=EPOCH)[0] == 200, f"{path}: 304 for the time of the Nix store alone")
        expect(fresh["Cache-Control"] == "no-cache", f"{path}: Cache-Control {fresh['Cache-Control']}")

    stale, own = old["/other.html", "identity"][2]["ETag"], ask("/other.html")[2]["ETag"]
    expect(ask("/other.html", Range="bytes=0-3", If_Range=stale)[0] == 200, "a range of the new file for the old ETag")
    expect(ask("/other.html", Range="bytes=0-3", If_Range=own)[0] == 206, "no range for the current ETag")

    status, _, headers = ask("/assets/app-BBBBBBBB.js")
    expect((status, headers["Cache-Control"]) == (200, YEAR), f"hashed file: {status} {headers['Cache-Control']}")
    for path in ("/assets/app-AAAAAAAA.js", "/assets/", "/dev.html"):
        status, _, headers = ask(path)
        expect(
            status >= 400 and headers.get_all("Cache-Control") == ["no-store"],
            f"{path}: {status} {headers.get_all('Cache-Control')}, not one no-store",
        )
        expect(headers["ETag"] is None, f"{path}: an error with the ETag {headers['ETag']}")
    plain = ask("/")[2]

with Server(second, PAPERCUTS_URL="https://papercuts.example"):
    status, body, _ = ask("/", **condition(plain))
    expect(status == 200 and b"papercuts.js" in body, f"/ with the papercuts tag: {status} for the ETag without it")

for fault in faults:
    print(f"deploys: {fault}")
print(f"deploys: {len(faults)} faults")
sys.exit(bool(faults))

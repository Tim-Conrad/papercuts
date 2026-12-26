import hashlib
import os
import sys
from pathlib import Path


def addresses(path):
    yield path
    if path.endswith("index.html"):
        yield path.removesuffix("index.html")


def ascii_lower(path):
    return os.fsdecode(os.fsencode(path).lower())


def main(site):
    contents = {}
    for folder, _, names in os.walk(site, followlinks=True):
        for name in names:
            file = Path(folder, name)
            if not file.is_file():
                continue
            with file.open("rb") as stream:
                digest = hashlib.file_digest(stream, "sha256").hexdigest()
            path = f"/{file.relative_to(site)}"
            for address in addresses(path):
                contents.setdefault(ascii_lower(address), set()).add(f"{path} {digest}")
    longest = max((len(os.fsencode(a)) for a in contents), default=0)
    bucket = 256
    while bucket < 2 * longest + 64:
        bucket *= 2
    print(f"map_hash_bucket_size {bucket};\nmap_hash_max_size {max(2048, 4 * len(contents))};")
    print("map $uri $site_etag {\n  default '';")
    for address, files in sorted(contents.items()):
        digest = hashlib.sha256("\n".join(sorted(files)).encode(errors="surrogateescape")).hexdigest()[:32]
        quoted = address.replace("\\", "\\\\").replace('"', '\\"')
        print(f"""  "{quoted}" '"{digest}"';""")
    print("}")


sys.stdout.reconfigure(errors="surrogateescape")
main(*sys.argv[1:])

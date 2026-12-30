"""A stand-in for headless Chrome: fetch the page, then write a small PNG.

It fails the way a browser does when the page cannot be reached, so tests see the app ran."""
import sys
import urllib.request
import zlib
import struct

args = sys.argv[1:]
target = next(a.split("=", 1)[1] for a in args if a.startswith("--screenshot="))
url = args[-1]
opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
with opener.open(url, timeout=5) as r:
    body = r.read()
if b"<html" not in body:
    sys.exit("not a page")


def chunk(kind, data):
    return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data) & 0xffffffff)


png = b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", 1, 1, 8, 2, 0, 0, 0)) \
    + chunk(b"IDAT", zlib.compress(b"\x00\xff\xff\xff")) + chunk(b"IEND", b"")
open(target, "wb").write(png)

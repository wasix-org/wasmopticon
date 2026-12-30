#!/usr/bin/env python3
"""check.py <url>: one cold request, then 20 more, 4 at a time. Ends within a minute."""
import collections, concurrent.futures as cf, http.client, json, re, ssl, statistics, sys, time
from urllib.parse import urlsplit

url = urlsplit(sys.argv[1])
END = time.monotonic() + 58


def get(n):
    left = END - time.monotonic()
    if left < 1:
        return n, None, 0, {}, {"error": "skipped: out of time"}
    start = time.monotonic()
    status, headers, body = None, {}, {}
    try:
        if url.scheme == "https":
            c = http.client.HTTPSConnection(url.hostname, url.port or 443, timeout=left,
                                            context=ssl.create_default_context())
        else:
            c = http.client.HTTPConnection(url.hostname, url.port or 80, timeout=left)
        c.request("GET", "/?n=%d" % n, headers={"Host": url.netloc})
        r = c.getresponse()
        status, headers = r.status, {k.lower(): v for k, v in r.getheaders()}
        text = r.read().decode(errors="replace")
        try:
            body = json.loads(text)
        except ValueError:
            text = re.sub(r"(?s)<(style|script|svg).*?</\1>|<[^>]+>", " ", text)
            body = {"error": "not JSON: " + " ".join(text.split())[:200]}
    except Exception as e:
        body = {"error": f"{type(e).__name__}: {e}"}
    return n, status, (time.monotonic() - start) * 1e3, headers, body


def show(result):
    n, status, took, _, b = result
    ms = b.get("ms", {})
    times = " ".join(f"{k}={v:.0f}" for k, v in ms.items())
    good = status == 200 and b.get("ok") is True
    print(f"{n:3} {status} {'correct' if good else 'FAILED '} {took:6.0f} ms  instance {b.get('instance', '-')}  {times}"
          + ("" if good else f"  {b.get('error') or b} device_lost={b.get('device_lost')}"), flush=True)
    return good


first = get(0)
print("cold request:")
good = show(first)
print("  adapter:", json.dumps(first[4].get("adapter")))
print("  headers:", {k: v for k, v in first[3].items() if k.startswith("x-edge") or k in ("server", "via")})
print("20 more, 4 at a time:")
results = [first]
with cf.ThreadPoolExecutor(4) as pool:
    for f in cf.as_completed([pool.submit(get, n) for n in range(1, 21)]):
        results.append(f.result())
        good &= show(results[-1])
passed = [r for r in results[1:] if r[1] == 200 and r[4].get("ok")]
print(f"{len(passed)} of {len(results) - 1} warm requests correct;", "instances:",
      dict(collections.Counter(r[4].get("instance", "-") for r in results)))
if passed:
    for name, values in [("request", [r[2] for r in passed])] + [
            (k, [r[4]["ms"][k] for r in passed]) for k in ("setup", "small", "large", "total")]:
        print(f"  {name:8} median {statistics.median(values):6.0f} ms, max {max(values):6.0f} ms")
sys.exit(not good)

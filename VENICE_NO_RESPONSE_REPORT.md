# api.venice.ai: chat completions accepted and never answered (no HTTP response at all)

Filed from a live deployment. Prepared 2026-09-22, all times UTC unless marked local (local = UTC+2).
Everything below is measured from our own logs, SDK debug output and standalone probes; nothing is
inferred from the provider's documentation.

## 1. Summary

On 2026-09-22 between 07:04 and 18:03, `POST https://api.venice.ai/api/v1/chat/completions` accepted a
fraction of our requests and then never answered them. The client wrote the whole request body, the TLS
connection stayed healthy, and no status line, no error body, no `429`, no `5xx` and no connection close
ever arrived. The request simply stayed silent until our own timeout fired. The failures arrive in
bursts, and an immediate retry of the same payload answers normally.

- 2026-09-21: 492 requests, 0 non-2xx.
- 2026-09-22: 346 requests, 308 `200`, 38 requests carrying our own `status=499` ("we gave up")
  marker: 37 of them after waiting out a full timeout, one an immediate supersede at 07:04:12 (63ms).
  Zero responses carrying any provider status or error text.
- A second, independent deployment (separate database, separate process, separate checkout) stalled 29
  times the same day, the worst after **489.7 seconds** of silence, with a sustained cluster of 30-second
  timeouts from 10:17 to 12:12 UTC.
- The two deployments stalled **ten seconds apart** at 18:03 (18:03:18 and 18:03:28 UTC) despite sharing
  nothing but the endpoint and the key.


The distinction that matters: this is not an error response we failed to read. It is the absence of any
response. Section 4 shows the checks that establish that.

## 2. What we send

- `POST /api/v1/chat/completions`, non-streaming, `Accept: application/json`, `Authorization: Bearer <key>`.
- `model: deepseek-v4-1-flash` (also reproduced on `deepseek-v4-flash`), `max_tokens: 4096`.
- Provider options we pass: `venice_parameters: {"disable_thinking": true}`.
- Client: Python 3.12.13, `openai` 2.26.0 over `httpx` 0.28.1 / `httpcore` 1.0.8, Windows 11.
- Connection: pooled keep-alive from the application. The standalone reproducer (section 6) uses a
  **fresh TCP connection and a fresh TLS session for every attempt** and stalls identically, so a stale
  pooled connection is not the explanation.
- Resolved address during the incident: `104.18.29.226` (Cloudflare). Successful responses carry
  `Server: cloudflare`, `x-venice-version: outerface-api-server-us-east1-06475-6qs`, `CF-RAY: ...-MXP`,
  and `x-cloud-trace-context`; stalled requests carry none of these because no headers ever arrive.

## 3. What we observe

Abandoned requests by our own timeout value, with the burst windows (2026-09-22):

| Window (UTC) | Requests | Elapsed at abandonment |
|---|---|---|
| 07:19 - 07:28 | 6 | 59s, 87s, 120s x3, 180s |
| 07:41 - 08:10 | 9 | 17s, 26s, 60s x4, 60.0s, 60.0s, 120s |
| 09:10 - 09:21 | 4 | 60s x4 |
| 09:35 - 10:04 | 13 | 19.2s, 20.0s x6, 59.5s, 60.0s x4 |
| 10:14, 11:56, 12:26, 16:56, 18:03 | 5 | 20.0s each |

(One further `499` at 07:04:12 with 63ms elapsed was our own immediate supersede, not a stall. The
30-second values seen on the second deployment after 10:17 UTC are that deployment's own cap; before it
had one, its abandonments ran to 180s, 187s, 476.5s and 489.7s.)


Client-side evidence for one of them, from `httpcore` DEBUG output (SDK logging, one probe run):
`send_request_body.complete` appears **8** times and `receive_response_headers.complete` appears **7**
times. Exactly one request was written to the socket and never answered. That is the whole failure.

Also observed:

- The socket never received a FIN or RST during the wait; it stayed silent for the full timeout.
- Siblings issued in the same second, on the same client, same key, same connection pool, answered in
  about 1s.
- Our Langfuse trace for one affected turn has `output = NULL` with **zero observations**, i.e. the
  generation never returned. A third independent record agrees with the first two.

## 4. Why this is not a client-side swallow of a provider error

You asked (reasonably) whether we are dropping your error. We checked all four ways it could happen:

1. **Our adapter records every failure branch.** The OpenAI-compatible adapter writes a record for a
   cancellation (`499`), a timeout (`504`) and for any other exception (with the exception text). A
   provider `4xx`/`5xx` reaches the third branch and is recorded with the error string.
2. **The record contains none.** Today: 308 responses with `status=200`, 38 with `status=499` (our own
   marker), and **zero** response lines carrying any provider status or any error text. Yesterday: 492
   responses, zero non-2xx.
3. **Venice answers errors promptly when it has one to give.** While building this report we sent a
   deliberately malformed request (an SDK-level field that the SDK normally unwraps, so it reached the
   wire raw). Venice answered `HTTP/1.1 400 Bad Request` in 203-282ms with a structured body
   (`{"error":"Invalid request parameters","issues":[{"code":"unrecognized_keys","keys":["extra_body"]}]}`).
   After more than 50 such non-success responses the key was rate-limited, and that too was answered
   immediately: `HTTP/1.1 429 Too Many Requests` in about 200ms
   (`"Too many failed attempts (> 50) resulting in a non-success status code. Please wait 30 seconds and try again."`).
   Both responses were received inside a quarter of a second. Silence is therefore not how this endpoint
   reports a rejected request.
4. **No response headers, no status, no body, no close.** A response that was merely hard to parse would
   still have delivered a status line and headers, and would appear in the record above.

## 5. What we ruled out, each by measurement

- **The prompt.** A two-word prompt (`Reply with the single word: ok`) stalls at the same rate in the
  same minutes as our real 25k-character turns, and a request that genuinely stalled, replayed verbatim
  afterwards, answered 4 out of 4 times in 1.5-2.2s. A prompt the endpoint objected to would fail again.
- **Prompt size.** Failure rate is flat across sizes: 3k-8k characters 15.3%, 8k-20k 15.5%, 20k+ 13.5%.
  The most frequent failing shape is one fixed system prompt with user bodies from 2.2k to 12.9k
  characters, all failing.
- **The API key.** It authenticates fine: 25 consecutive valid raw requests at 19:25-19:26 UTC all
  returned `200`, first byte 610-2359ms (median 672ms).
- **Rate limits.** `x-ratelimit-remaining-requests` stayed between 180 and 224 of 225 throughout, and the
  application never received a `429` in either day's log.
- **The model.** Interleaved A/B (alternating per request, to avoid the burstiness): the sibling model
  `deepseek-v4-flash` dropped 1 of 60 while `deepseek-v4-1-flash` dropped 0 of 60. Endpoint-level, not
  model-specific.
- **Client construction.** Shared pooled client and one-client-per-request, interleaved in the same
  rounds: shared stalled 1/8, 3/8, 0/8, 0/8, 2/8, 0/8; per-request stalled 1/8, 4/8, 1/8, 1/8, 0/8, 0/8.
  Both stall.
- **Concurrency.** A single sequential request, alone, stalls too. No concurrency is required.
- **Our network path.** In the same minutes, an unrelated Cloudflare-hosted service answered 0/20 dropped
  and our observability host 0/20 at 412ms. Interface MTU and path-MTU probes to `api.venice.ai` are
  clean, and the TLS handshake takes 31-125ms.
- **Our machine.** No disk or CPU starvation in the windows; the application's own endpoint probe
  succeeded mid-incident.

## 6. Reproducer

Standard library only, so the result cannot be attributed to a client library. Fresh TCP + TLS per
attempt; it prints the UTC timestamp, resolved IP, **local source port**, connect/TLS milliseconds,
first-byte milliseconds, the status line, and on a stall whether the peer closed the connection or stayed
silent. Full script: `C:\Users\SERVREMU\AppData\Local\Temp\venice_raw_probe.py` (60 attempts, 20s read
timeout, output `venice_raw.out`).

```python
import json, socket, ssl, time
from datetime import datetime, timezone

HOST = "api.venice.ai"
PATH = "/api/v1/chat/completions"
KEY = "<api key>"           # read from our endpoint row at run time; never printed
BODY = json.dumps({
    "model": "deepseek-v4-1-flash",
    "messages": [{"role": "user", "content": "Reply with the single word: ok"}],
    "max_tokens": 16,
    "venice_parameters": {"disable_thinking": True},   # top level: the SDK normally unwraps this
}).encode()

def attempt(n):
    rec = {"n": n, "utc": datetime.now(timezone.utc).isoformat(), "ip": socket.gethostbyname(HOST)}
    t0 = time.monotonic()
    sock = socket.create_connection((HOST, 443), timeout=10)
    rec["local_port"] = sock.getsockname()[1]           # what your logs need
    tls = ssl.create_default_context().wrap_socket(sock, server_hostname=HOST)
    tls.settimeout(20)
    head = (f"POST {PATH} HTTP/1.1\r\nHost: {HOST}\r\nAuthorization: Bearer {KEY}\r\n"
            f"Content-Type: application/json\r\nContent-Length: {len(BODY)}\r\n"
            "Connection: close\r\n\r\n").encode()
    tls.sendall(head + BODY)
    t_send = time.monotonic()
    try:
        first = tls.recv(1)
    except socket.timeout:
        rec |= {"outcome": "NO RESPONSE", "detail": "silent for 20s, peer never closed"}
        return rec
    rec |= {"first_byte_ms": round((time.monotonic() - t_send) * 1000),
            "outcome": "PEER CLOSED" if first == b"" else "RESPONSE"}
    return rec

for n in range(60):
    print(json.dumps(attempt(n)), flush=True)
```

Timing note, stated plainly: the failure is bursty, and it did **not** reproduce in the two runs made
while writing this report: 60 attempts at 19:24 UTC whose payload was invalid for a raw request (33
answered `400`, then 27 answered `429` once the failure limiter engaged, 0 silent), and 25 valid
attempts at 19:25-19:26 UTC that all returned `200` (first byte 610-2359ms, median 672ms). The
reproducer has to be run during a burst, which is why section 3 lists the windows.

## 7. What would settle it

1. For the windows in section 3, do your logs show these requests arriving at all? We can supply the
   source IP and local source port together with the UTC timestamps from the reproducer, plus the
   `CF-RAY` values from the successful calls around them.
2. Is there any known condition in which `outerface-api-server-us-east1` (the `x-venice-version` we see)
   accepts a request and never answers it - worker restart, queue overflow, a per-request timeout that
   does not produce a response? A request that is dropped without a response is indistinguishable from a
   network black hole on our side, which is why we cannot close this ourselves.
3. Can the failure-based limiter we triggered (`Too many failed attempts (> 50)`) ever discard a request
   silently rather than answering `429`? We only ever saw it answer, but the wording suggests a
   request-counting mechanism that could in principle act on an in-flight request.

## 8. Impact on our side

Each abandoned request holds the caller until its own timeout, and our message queue processes one turn
at a time, so a single stalled generation freezes every queued chat, event and beat behind it, and
delays the corresponding trace until the call ends. That is why we care about the tail as much as the
rate.

## 9. Evidence files on our side

- `logs/cortex_api.log` (our per-request record, UTC): every request and its outcome, including the 38
  `status=499` abandonments and the absence of any provider error.
- `logs/synth.log` (local time): the caller's own warnings, e.g.
  `generate_response timed out after 60.0s (attempt 1/3)`.
- `C:\Users\SERVREMU\AppData\Local\Temp\variant_sdk.log`: `httpcore` DEBUG for a probe run (8 sends, 7
  receives).
- `C:\Users\SERVREMU\AppData\Local\Temp\venice_raw.out`, `venice_raw2.out`: raw-socket probe output.

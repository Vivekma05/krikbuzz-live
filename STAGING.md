# Single-instance staging runbook

These steps require separate approval for provider access, cost, public exposure and deployment. The local suite requires no provider key.

## Hosting

1. Use an authorized source revision in a Railway service, ideally Singapore for an India-based test. Use Railpack with the repository root, Python 3.12 and requirements.txt. The checked-in railway.toml starts one foreground process and checks /api/health. No extra worker, reverse proxy, Docker image, Redis or frontend build is required.
2. Before the first start, attach one persistent volume at /data. Leave DB unset for /data/cricket.db or specify that absolute path. Railway supplies RAILWAY_VOLUME_MOUNT_PATH. The server and admin command reject missing volume configuration on Railway and paths outside the volume. This guard cannot verify the actual durability of the backing disk.
3. Use one replica, WORKER=1, HOST=0.0.0.0, the injected PORT and no REDIS_URL. Disable sleeping. Enable restart on failure, backups, disk and cost alerts. Leave LLM_CALL_LIMIT=0 and the provider key absent for initial checks. Set an approved usage ceiling. Reaching a hosting hard limit can take the service offline.
4. Enable a generated HTTPS domain with WebSocket upgrades on the same port. Confirm HTTP 200 with {"status":"ok"} and advancing lastBall.seq. The health route returns 503 for unreadable SQLite or a stalled active simulator (10 seconds). Monitor delivery gaps separately against the 3 second requirement.
5. With synthetic data, save the last seq, a known ball, a fan login, a pick and chat. Restart once before timed testing. Confirm the same ball, login, pick, chat and increasing seq survive, and reconnect with the saved cursor. Stop if state is lost. Use SQLite-aware backups and test a restore separately. A volume-backed restart interrupts service. Never share a WAL file across machines.

The [trial](https://docs.railway.com/pricing/free-plan) can cover a short test if verified and within credit and disk limits. Limited trials restrict egress. Free services can sleep. [Hobby](https://docs.railway.com/pricing/plans) starts at USD 5/month including USD 5 usage. [Volume limits](https://docs.railway.com/volumes/reference) apply. At 2.3 seconds per ball, synthetic rows alone suggest about 20 MB/day before WAL, users, chat, provider accounting and backups. A 0.5 GB trial disk is short-lived. Avoid full-history reads on long runs. Before broader exposure add abuse limits for signup, login, Ask and history reads.

## Real provider acceptance gate

Use an approved HTTPS Chat Completions endpoint supporting temperature 0 and max_tokens. Set LLM_API_KEY in server secret storage only. Use synthetic inputs and obtain consent before forwarding user content. One untested low-cost candidate is [OpenRouter](https://openrouter.ai/meta-llama/llama-3.1-8b-instruct) with LLM_BASE_URL=https://openrouter.ai/api/v1 and LLM_MODEL=meta-llama/llama-3.1-8b-instruct. Confirm current availability, data policy, routing rates and budget before enabling it. [Free model limits](https://openrouter.ai/docs/api/reference/limits) cannot sustain the simulator's roughly 27 requests/minute including summaries.

- Start with a fresh staging database and a small approved test window. For example set LLM_CALL_LIMIT=100, LLM_RPM=40 and LLM_TASKS=commentary,summary,ask,moderation. Use LLM_STRICT_MODERATION=1 to require a provider verdict for chat. For interactive tests alone omit commentary and summary to conserve slots.
- Every attempt reserves a slot before dispatch, including failures. No automatic resets or retries. On a reused database set the ceiling to the existing maximum ID plus the **approved** additional allowance. Restoring an older database can rewind accounting. All tasks share the cap. Use separate provider-side spend controls too. Request counts do not guarantee a dollar amount.
- Ask defaults to a 10-second total provider timeout. Set `LLM_ASK_TIMEOUT_SECONDS` between 2 and 12 inclusive to tune it. Invalid settings skip Ask with `reason=configuration`. Other tasks keep 1.6 seconds. For an authorized Ask-only check, limit tasks to `ask` and allow one additional attempt. Ask “Who is the top scorer?” once and compare with the stored innings when the question arrived. Look for `task=ask` and `provider=accepted` on the same log line. An upstream HTTP 200 alone cannot prove acceptance. Both `provider=timeout` and `provider=invalid` consume the attempt and return the computed fallback.
- Watch server logs for provider=accepted by task and sequence. Cross-check the provider usage dashboard. Inspect aggregate outcomes on the server with the read-only query below. A reserved entry can indicate an interrupted attempt. A skipped call makes no row. The logs report each skip reason once per task per process.

```sql
SELECT task, outcome, COUNT(*) FROM provider_calls GROUP BY task, outcome;
SELECT COALESCE(MAX(id),0) FROM provider_calls;
```

- Observe a full innings and three highlights. Compare lines and answers to stored balls at the question time. Try “Who is the top scorer?”, an unsupported future score, benign chat, a local abuse rejection (422) and a provider-only moderation case. Verify rejection prevents broadcast. Record accepted responses for **each** provider task and count timeouts, invalid output, errors and skips separately. A plausible line, a local rejection or a stub pass cannot establish provider success.
- Unsupported questions are refused locally. Missing, exhausted, invalid or timed-out provider results use deterministic grounded lines and answers. Local moderation always runs first. In strict mode a missing remote verdict yields 503 and no insert. Otherwise local moderation is sufficient. Return the call ceiling to zero and strict mode to zero after the approved window.

## External latency gate

Only run against a target you control and have authorization to load. From an independent network with a synchronized clock, use the actual HTTPS origin, without an authentication proxy or redirects. Run once with remote calls disabled and separately during an approved live-provider window. Record region, UTC time, deployed commit and provider outcomes.

```sh
python network_test.py https://YOUR-STAGING-HOST --clients 50 --balls 10 --missed 3 --timeout 90
```

The read-only probe uses the same WSS origin, checks health before and after, starts near the current head and verifies two common live sequence ranges. It disconnects everyone, observes the actual missed range over HTTP, reconnects with the saved cursor and compares ordered seq and timestamp pairs against persisted history. Extra deliveries during handshakes are checked but excluded from timed live samples. Reconnect timing includes the handshake through receipt of the last known missed ball.

Limits are 50 clients, 20 live balls per window, 10 requested missed balls and a 180 second deadline. Live delay runs from the server's pre-commit ball timestamp through client JSON parsing. Five health probes per side bound clock offset via X-Krikbuzz-Time. The reported percentiles use the midpoint. A pass requires the worst upper bound below 1 second, contiguous delivery and gaps at most 3 seconds. Clock uncertainty crossing the threshold is inconclusive. Clock disagreement, missing frames and timeouts fail the run. Any non-pass exits nonzero.

On fast loopback connections a request can start and finish on the same clock tick. The probe expands each offset interval by one client wall-clock tick plus one microsecond on either side for the rounded health timestamp. This increases the uncertainty included in the worst-case delay. It never subtracts the margin from the upper bound. Disjoint intervals still fail.

One runner measures one route, not worldwide performance or browser paint. Repeat from representative networks. Loopback HTTP/WS validation excludes public TLS, routing and proxy behavior.

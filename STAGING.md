# Single-instance staging runbook

These steps require separate approval for provider access, cost, public exposure and deployment. The local suite requires no provider key.

## Hosting

1. Use an authorized source revision in a Railway service, ideally Singapore for an India-based test. Use Railpack with the repository root, Python 3.12 and requirements.txt. The checked-in railway.toml starts one foreground process and checks /api/health. No extra worker, reverse proxy, Docker image, Redis or frontend build is required.
2. Before the first start, attach one persistent volume at /data. Leave DB unset for /data/cricket.db or specify that absolute path. Railway supplies RAILWAY_VOLUME_MOUNT_PATH. The server and admin command reject missing volume configuration on Railway and paths outside the volume. This guard cannot verify the actual durability of the backing disk.
3. Use one replica, WORKER=1, HOST=0.0.0.0, the injected PORT and no REDIS_URL. Disable sleeping. Enable restart on failure, backups, disk and cost alerts. Leave LLM_CALL_LIMIT=0 and the provider key absent for initial checks. Set an approved usage ceiling. Reaching a hosting hard limit can take the service offline.
4. Enable a generated HTTPS domain with WebSocket upgrades on the same port. Confirm HTTP 200 with {"status":"ok"} and advancing lastBall.seq. The health route returns 503 for unreadable SQLite or a stalled active simulator (10 seconds). Monitor delivery gaps separately against the 3 second requirement.
5. With synthetic data, save the last seq, a known ball, a fan login, a pick and chat. Restart once before timed testing. Confirm the same ball, login, pick, chat and increasing seq survive, and reconnect with the saved cursor. Stop if state is lost. Use SQLite-aware backups and test a restore separately. A volume-backed restart interrupts service. Never share a WAL file across machines.

The [Railway trial and Free plan](https://docs.railway.com/pricing/free-plan) have separate limits. The trial stops at 30 days or credit exhaustion. Plan for a backup, a switch to Free and an approved redeployment before expiry. Verify that the volume and URL survive. Free containers can sleep and stop when monthly credits run out. [Resource limits](https://docs.railway.com/pricing/plans) include 0.5 GB RAM on Free, 1 GB on Trial and a 0.5 GB volume on either. The local Qwen process reached a 1.53 GB Windows working set during a single Ask probe. Avoid loading this model on either tier.

For a conservative 40-day window through the end of 31 January, 82.72 MB already used on 23 December plus compact writes projects to about 372 MB before additional traffic and operational overhead. Each extra day on legacy writes adds roughly 12 MB to this projection. Check actual usage and re-estimate before any cutover. The existing deployment continues to write legacy records until updated. Rate-limit public requests and monitor free disk space.

### Railway continuity checklist

1. Before any approved change, record the current sequence and actual volume usage, verify an off-volume backup and confirm the plan transition preserves the service URL and data. Recheck remaining trial time in the workspace dashboard. The 23 December reading of 29 days points to approximately 21 January, possibly earlier if credits run out.
2. After approval, use the normal server with LLM_CALL_LIMIT=0 for unlimited local commentary. Keep the model files for Qwen off the volume. Confirm no provider attempts, compare recent stored lines with the local decoder and run the WSS test below. Verify disk growth, service memory, reconnect after restart and delivery cadence under actual traffic.
3. Arrange the Free transition before trial expiry and allow for interruption. Check the same URL from a fresh client after an idle period. Sleeping or stopped containers cannot simulate continuously. If continuous generation is required, arrange an approved always-on host before the trial ends. Check billing and disk usage through the end of 31 January.

### SQLite backup and restore rehearsal

Use a trusted host with local access to the SQLite file and a private destination outside the repository and web root. Keep enough room for a full copy. Files contain accounts, password hashes, session digests and chat. Protect them as production data. The backup command does not connect to Railway or transfer files.

```sh
python backup_match.py /path/to/cricket.db /private/backups/new-snapshot
python -B -m unittest -v test_backup
```

The destination must be new. SQLite copies the committed state including writes still in the WAL. The command consolidates the copy into a standalone database, checks SQLite integrity, counts the application tables and verifies delivery identities, timestamps and contiguous sequence numbers starting at one. It writes aggregate results to `verified.json`. Use only a successful run with a valid report. A failed run may leave a partial directory. These checks cannot detect loss of the newest rows without a separate expected sequence.

1. Compare the reported last sequence with the observed live sequence immediately before and after backup. For a final cutover, stop all writers first and require an exact match. Keep an independent protected copy off the service volume.
2. Restore `cricket.db` to a fresh isolated directory without any previous WAL files. Keep the snapshot unchanged. Use the matching code version, bind to loopback and disable external calls. Check an existing test account, leaderboard, saved chat, replay and pending commentary. Confirm new balls continue at the next sequence.
3. Never replace the active file under a running process. Restoring an older snapshot can lose recent writes, undo logouts and rewind provider limits. Resolve those differences before reopening service. The automated rehearsal uses disposable synthetic data and cannot verify the production volume.

### Free hosting candidate for offline AI

This option has not been provisioned or tested. [Oracle Always Free](https://docs.oracle.com/en-us/iaas/Content/FreeTier/freetier_topic-Always_Free_Resources.htm) lists a shared monthly allowance of 1,500 OCPU hours and 9,000 GB hours on Arm A1, plus 200 GB combined boot and block storage in the home region. A single Ubuntu 24.04 Arm64 VM.Standard.A1.Flex with 2 OCPUs, 6 GB RAM and a 50 GB boot volume would consume 1,488 OCPU hours and 4,464 GB hours in a 31-day month. Check unused quota, regional capacity and all network, storage and backup costs first. Stop if a paid resource or upgrade is needed. [Account verification](https://www.oracle.com/cloud/free/faq/) may require a card and temporary hold. Oracle can reclaim idle instances. This is no guarantee of continuous availability.

After separate approval, use one unprivileged service with a Python 3.12 environment and the [offline model setup](README.md#offline-inference). Start `python local_ai.py` under a restart supervisor with the repository as working directory, `WORKER=1`, `PORT=3000`, `DB=/var/lib/krikbuzz/cricket.db` on persistent local disk in a private writable directory, no provider key and no Redis. Keep the model outside the public directory. Use a trusted HTTPS hostname and reverse proxy to loopback port 3000 with WebSocket upgrade support on /ws. Keep that port private.

Verify model startup and accepted commentary, Ask and moderation decisions in logs. Check for timeouts and pending commentary during the 50-client WSS probe below. Test restart and backup restoration, monitor free space and availability, and check whether the instance is at risk of reclamation. Local Windows timings cannot establish Arm throughput.

### Storage estimate for a continuous run

Run `python storage_probe.py` with the application dependencies. The in-memory sample uses 50,000 seeded deliveries, synthetic timestamps, commentary and innings summaries. SQLite page growth measured 25,903,104 bytes for legacy snapshots with short commentary and 9,637,888 bytes for compact snapshots with the new local neural commentary. At one ball per 2.3 seconds this projects to 19.46 versus 7.24 MB/day, or 759 versus 282 MB over 39 days. These decimal estimates exclude existing data, users, picks, chat, provider accounting, WAL, backups and the separate 519 MB model. Measure actual growth and reserve space for recovery. A 500 MB volume alone cannot hold both the model and history.

New writes use compact records. Historical records remain readable and take their original space. Upgrade all readers together since older versions cannot read compact rows. Preserve a pre-upgrade backup. Never truncate the log to reclaim space.

Optional conversion on a separate disk with room for a copy, journal and VACUUM workspace:

1. Stop writers and take a consistent SQLite backup including committed WAL changes. Keep it private and retain the original.
2. Run `python compact_history.py backup.db smaller.db` with a fresh destination in a private directory. It checks delivery equality, vacuums the copy and checks SQLite integrity. Discard any incomplete output on failure.
3. Test the new copy in isolation with the updated code. Check historical sequences, commentary, summaries, logins, picks and chat before any approved cutover. Keep writers stopped until cutover or repeat from a fresh backup to avoid losing newer changes.

## Real provider acceptance gate

On Railway, the updated HTTP client requires the exact [OpenRouter free router](https://openrouter.ai/openrouter/free) with LLM_BASE_URL=https://openrouter.ai/api/v1 and LLM_MODEL=openrouter/free. Keep calls disabled until approved. Use synthetic data and obtain consent before forwarding any user content. Store keys only in server secrets.

The [standard unpaid quota](https://openrouter.ai/docs/api/reference/limits) is 20 requests per minute and 50 per day. Local guardrails allow at most 20 per rolling minute and 48 per rolling 24 hours per database. Ask gets 20, moderation 16, commentary 8 and summaries 4. Background attempts are spaced at least three hours for commentary and six for summaries. Other apps sharing the account may use its allowance. For local neural commentary on every delivery, omit commentary from LLM_TASKS and use the standard server. Verify genuine model acceptance separately for each task.

- For a fresh isolated database use a small approved window such as LLM_CALL_LIMIT=4, LLM_RPM=4 and LLM_TASKS=commentary,summary,ask,moderation. Strict moderation returns 503 when a verdict is unavailable, including quota exhaustion. For interactive tests alone omit commentary and summary.
- Every attempt reserves a slot before dispatch, including failures. No automatic resets or retries. On a reused database set the ceiling to the existing maximum ID plus the **approved** additional allowance. Restoring an older database can rewind accounting. All tasks share the cap. Use separate provider-side spend controls too. Request counts do not guarantee a dollar amount.
- Ask defaults to a 10-second total provider timeout. Set `LLM_ASK_TIMEOUT_SECONDS` between 2 and 12 inclusive to tune it. Invalid settings skip Ask with `reason=configuration`. Other tasks keep 1.6 seconds. For an authorized Ask-only check, limit tasks to `ask` and allow one additional attempt. Ask “Who is the top scorer?” once and compare with the stored innings when the question arrived. Look for `task=ask` and `provider=accepted` on the same log line. An upstream HTTP 200 alone cannot prove acceptance. Both `provider=timeout` and `provider=invalid` consume the attempt and return the computed fallback.
- Watch server logs for provider=accepted by task and sequence. Cross-check the provider usage dashboard. Inspect aggregate outcomes on the server with the read-only query below. A reserved entry can indicate an interrupted attempt. A skipped call makes no row. The logs report each skip reason once per task per process.

```sql
SELECT task, outcome, COUNT(*) FROM provider_calls GROUP BY task, outcome;
SELECT COALESCE(MAX(id),0) FROM provider_calls;
```

- Observe a full innings and three highlights. Compare lines and answers to stored balls at the question time. Try “Who is the top scorer?”, an unsupported future score, benign chat, a local abuse rejection (422) and a provider-only moderation case. Verify rejection prevents broadcast. Record accepted responses for **each** provider task and count timeouts, invalid output, errors and skips separately. A plausible line, a local rejection or a stub pass cannot establish provider success.
- Unsupported questions are refused locally. Missing, exhausted, invalid or timed-out provider results use local neural commentary and computed answers. Local moderation always runs first. In strict mode a missing remote verdict yields 503 and no insert. Otherwise local moderation is sufficient. Return the call ceiling to zero and strict mode to zero after the approved window.

## External latency gate

Only run against a target you control and have authorization to load. From an independent network with a synchronized clock, use the actual HTTPS origin, without an authentication proxy or redirects. Run once with remote calls disabled and separately during an approved live-provider window. Record region, UTC time, deployed commit and provider outcomes.

```sh
python network_test.py https://YOUR-STAGING-HOST --clients 50 --balls 10 --missed 3 --timeout 90
```

The read-only probe uses the same WSS origin, checks health before and after, starts near the current head and verifies two common live sequence ranges. It disconnects everyone, observes the actual missed range over HTTP, reconnects with the saved cursor and compares ordered seq and timestamp pairs against persisted history. Extra deliveries during handshakes are checked but excluded from timed live samples. Reconnect timing includes the handshake through receipt of the last known missed ball.

Limits are 50 clients, 20 live balls per window, 10 requested missed balls and a 180 second deadline. Live delay runs from the server's pre-commit ball timestamp through client JSON parsing. Five health probes per side bound clock offset via X-Krikbuzz-Time. The reported percentiles use the midpoint. A pass requires the worst upper bound below 1 second, contiguous delivery and gaps at most 3 seconds. Clock uncertainty crossing the threshold is inconclusive. Clock disagreement, missing frames and timeouts fail the run. Any non-pass exits nonzero.

On fast loopback connections a request can start and finish on the same clock tick. The probe expands each offset interval by one client wall-clock tick plus one microsecond on either side for the rounded health timestamp. This increases the uncertainty included in the worst-case delay. It never subtracts the margin from the upper bound. Disjoint intervals still fail.

One runner measures one route, not worldwide performance or browser paint. Repeat from representative networks. Loopback HTTP/WS validation excludes public TLS, routing and proxy behavior.

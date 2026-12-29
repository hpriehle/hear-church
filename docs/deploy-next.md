# Next deploy: hub and site from `chat/hc-release-ready`

Written 2026-12-29. Needs Harrison's yes. The hub and the site don't depend on each other: either can go first, or alone.

| | Live now | After |
|---|---|---|
| Hub (`rr-vps`, `church-translate.service`, `/home/translate/church-translate`) | `4df067e` | `chat/hc-release-ready` |
| Site (Cloudflare Worker `hearchurch-download`) | `1d54db2` | `chat/hc-release-ready` |

- **No database change, no new dependency, no new env variable.** `uv.lock`, `pyproject.toml` and the tables are the
  same as on `4df067e`.
- Rehearsed on 2026-12-29 with made-up churches: `4df067e` → this branch → back to `4df067e` on one data folder. Balances,
  trial, sign-ins, devices and listener links stayed the same both ways.
- This does not release a Mac, Intel or Windows app. Their fixes on this branch reach churches only with an app release.

## When not to deploy

- Any time on a **Sunday**, or on **Saturday evening** US time (Sunday has begun in Europe and Africa).
- While a meeting is running (step 1 checks it), or shortly before one is due.

The site can go out during a meeting: listener pages, sound and captions come from the hub, not from the Worker.

## Hub

On the server: `ssh root@rr-vps`. Paste the blocks in order, in the same shell.

**1. No meeting running?** Must print `[]`. (The demo congregation is always live and isn't listed here.)

```sh
cd /home/translate/church-translate
U=church-translate.service
G="sudo -u translate git -c safe.directory=*"
python3 -c 'import sqlite3; print(sqlite3.connect("file:data/hearchurch.db?mode=ro", uri=True).execute("SELECT c.slug, s.code FROM sessions s JOIN congregations c ON c.id = s.congregation_id WHERE s.ended_at IS NULL").fetchall())'
```

**2. Fetch and check, hub still running.** `OLD` must be `4df067e…`, and the last line must be `fast-forward ok`. If not, stop:
someone deployed something else since this was written.

```sh
OLD=$($G rev-parse HEAD); echo "$OLD"
$G status --short --untracked-files=no
$G fetch -q origin chat/hc-release-ready && NEW=$($G rev-parse FETCH_HEAD); echo "$NEW"
$G merge-base --is-ancestor "$OLD" "$NEW" && echo "fast-forward ok"
```

`status` should print nothing. If it lists changed files, look at them first: the switch would stop on them.

**3. Stop and back up.** From here phones are cut off. Must print `ok`.

```sh
systemctl stop $U
B=data/hearchurch.db.pre-release-$(date +%F-%H%M)
sudo -u translate python3 -c 'import sqlite3,sys; d=sqlite3.connect(sys.argv[2]); sqlite3.connect(sys.argv[1]).backup(d); print(d.execute("PRAGMA integrity_check").fetchone()[0])' data/hearchurch.db "$B"
ls -l "$B"
```

**4. Switch, dependencies, start.**

```sh
$G checkout -q -B credits-live "$NEW"
sudo -u translate bash -lc "cd $PWD && ~/.local/bin/uv sync -q --extra linux --extra wolof"
systemctl start $U
```

Leave `data/hub-billing.env` alone. It already holds `STRIPE_SECRET_KEY`, `STRIPE_WEBHOOK_SECRET`,
`STRIPE_PAYMENT_METHOD_CONFIG`, `ANTHROPIC_API_KEY`, `RESEND_API_KEY`, `HC_TRIAL_EMAILS` and `HC_DEMO`. To see that all
seven are there, names only: `cut -d= -f1 data/hub-billing.env`.

**5. Health check.** The hub took 4 to 13 seconds to answer in the rehearsal (once 21, on a busy machine).

```sh
sleep 15; systemctl is-active $U; $G log -1 --oneline
journalctl -u $U --since "-2 min" --no-pager | grep -iE "traceback|error" | head
H=https://hearchurch.com
for p in /listen /start /account /c/harlem-1st /api/hc/c/harlem-1st /api/hc/billing; do
  printf '%s %s\n' "$(curl -sL -o /dev/null -w '%{http_code}' $H$p)" $p; done
curl -s -o /dev/null -w '%{http_code} webhook\n' -X POST $H/api/stripe/webhook -d '{}'
```

Good: `active`, the new commit, no error lines, **200** for the first five, **403** for `/api/hc/billing` (it wants a
signed-in Mac) and **400** for the webhook (bad signature; 503 would mean the env file isn't loaded). Then open
`https://hearchurch.com/account` on a phone, sign in, and see that the balance is what it was and the cards fit the screen.

**Rollback** (same shell; about as long as the deploy):

```sh
systemctl stop $U
$G checkout -q -B credits-live 4df067e
sudo -u translate bash -lc "cd $PWD && ~/.local/bin/uv sync -q --extra linux --extra wolof"
systemctl start $U
```

Then step 5 again, expecting `4df067e`.

- **Keep the database.** `4df067e` reads it as it is, including what was added in the meantime. Restoring the backup
  would lose sign-ups, meetings and purchases made since. Only if the database itself is damaged:
  `systemctl stop $U; rm -f data/hearchurch.db-wal data/hearchurch.db-shm; sudo -u translate cp "$B" data/hearchurch.db`, then start.
- **Don't use the `ROLLBACK:` line that `hc-deploy-hub.sh` prints.** It also removes the service's `billing.conf`, which
  takes away the Stripe, Anthropic and Resend keys: buying, translation on credits and sign-in codes would stop.

## What a listener in a running meeting would notice

This is why step 1 asks for no meeting. If one runs anyway:

- Sound and captions stop when the hub stops. The page says it is reconnecting.
- The hub was away about 8 seconds in the rehearsal. The church's computer tries again after 2 seconds, then 4, 8 and so
  on; phones try at least every 8 seconds. Expect a gap of roughly 10 to 30 seconds. What was said in the gap is not heard.
- The meeting carries on by itself as a new session on the hub, so captions start again from empty. Speech is billed once.
- Phones reconnect by themselves. A phone that blocks sound from restarting needs one tap; this was not tried on a real phone.
- If the hub is away for more than 10 minutes, a church with no credit left can't carry its meeting on.

## Site

From a checkout with **Node 22.23.4 or newer** (`node -v`; the Astro build refuses older ones, and the Beelink's own Node
is 22.22.0) and a wrangler signed in to the Cloudflare account. So far that was the Mac clone `~/tmp/hc-billing-check`.

**1. Note the live version** (its id is the rollback):

```sh
cd ~/tmp/hc-billing-check && git fetch -q origin chat/hc-release-ready && git checkout -q --detach FETCH_HEAD && git log -1 --oneline
cd download && npx --yes wrangler deployments list | tail -n 15
```

**2. Deploy.** This builds `site/` first; if the build fails, nothing is deployed. It adds five routes: `/languages*`,
`/multilingual`, `/features`, `/faq`, `/small-churches`. Downloads and update feeds are in R2 and don't change.
The Worker's secret `HUB_INGEST_TOKEN` stays as it is.

```sh
npx --yes wrangler deploy
```

**3. Health check.** All 200:

```sh
H=https://hearchurch.com
for p in / /features /faq /small-churches /multilingual /languages /languages/{french,wolof,spanish,russian,portuguese,ukrainian,persian,nepali,vietnamese,chinese,english} \
  /how-it-works /pricing /setup /lds /blog /download /privacy /terms /credits /sitemap.xml /appcast.xml /appcast-intel.xml /listen /start; do
  printf '%s %s\n' "$(curl -s -o /dev/null -w '%{http_code}' $H$p)" $p; done
curl -sI $H/download/HearChurch.dmg | head -1
curl -s $H/sitemap.xml | grep -c '<loc>'      # 25
```

**Rollback:** `npx --yes wrangler rollback <version id from step 1>` (seconds). The new routes stay, so the new addresses then
answer the hub's "Not found" page; everything else is as before. To take the routes away too, deploy the old commit:
`git checkout -q --detach 1d54db2 && npx --yes wrangler deploy`.

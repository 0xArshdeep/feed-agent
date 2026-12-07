# Running feed-agent on a Linux host

A small always-on VM (Ubuntu 24.04 LTS, 1 vCPU, 1 GB RAM is enough) runs the agent once a
day from a systemd timer. Nothing about a run is published: briefs, logs and memory stay
on the host, and the brief is emailed to one configured address.

## Layout on the host

| What | Path | Owner, mode |
| --- | --- | --- |
| Code at a release tag, with its venv | `/opt/feed-agent` | root, read-only to the service |
| Python used by the venv | `/opt/uv-python` | root |
| Briefs, run logs, memory DB | `/var/lib/feed-agent/{out,logs,data}` | feed-agent, 0700 |
| Non-secret settings | `/etc/feed-agent/feed-agent.env` | root:feed-agent, 0640 |
| Topic notes (optional) | `/etc/feed-agent/topics.local.md` | root:feed-agent, 0640 |
| API keys | `/etc/feed-agent/credentials/` | root, 0600 |

The service runs as the unprivileged `feed-agent` user. Keys reach it through systemd
`LoadCredential=` (a private per-run directory), not through its environment. The unit
also blocks loopback (except the local DNS stub), link-local (including cloud metadata)
and private address ranges at the OS level, in addition to the fetcher's own checks.

## Install

1. Create the VM with your SSH key. Allow inbound SSH only (provider firewall).
2. Copy and run the setup script as root, naming the release tag to deploy:

   ```sh
   scp deploy/setup.sh root@HOST:/root/
   ssh root@HOST sh /root/setup.sh v2.0
   ```

   It installs automatic security updates, turns off SSH passwords, creates the service
   user, installs a pinned `uv` (checksum-verified), checks out the tag, builds the venv
   with `uv sync --frozen --no-dev`, and installs and enables the timer. It writes no
   secrets.
3. Add the keys on the host. Each prompt reads without echo and leaves nothing in shell
   history:

   ```sh
   ssh -t root@HOST 'read -rs K && printf %s "$K" > /etc/feed-agent/credentials/anthropic_api_key'
   ssh -t root@HOST 'read -rs K && printf %s "$K" > /etc/feed-agent/credentials/resend_api_key'
   ```

   Use an Anthropic key from a workspace with a monthly spend limit, and a Resend key with
   sending access only.
4. Set the recipient in `/etc/feed-agent/feed-agent.env`:

   ```sh
   FEED_AGENT_EMAIL_TO=you@example.com
   ```

   With Resend's default test sender, this must be the Resend account's own address.
5. Optional: copy topic notes and an existing memory DB (so already-seen items are not
   reported again):

   ```sh
   scp config/topics.local.md root@HOST:/etc/feed-agent/topics.local.md
   ssh root@HOST install -d -m 0700 -o feed-agent -g feed-agent /var/lib/feed-agent/data
   scp data/memory.db root@HOST:/var/lib/feed-agent/data/memory.db
   ssh root@HOST chown feed-agent:feed-agent /var/lib/feed-agent/data/memory.db
   ```

## Run and check

```sh
systemctl start feed-agent.timer            # activate the daily schedule
systemctl start feed-agent.service          # one run now (blocks until it finishes)
systemctl list-timers feed-agent.timer      # next scheduled run
journalctl -u feed-agent.service -n 50      # output of the last runs
tail /var/lib/feed-agent/logs/scheduler.log # one line per run with its exit status
sudo -u feed-agent /opt/feed-agent/.venv/bin/python /opt/feed-agent/scripts/streak_check.py \
  --state-dir /var/lib/feed-agent
```

Exit codes: 0 ok, 1 run crashed, 2 missing or invalid configuration, 3 brief written but
not emailed. Run logs older than 90 days are deleted by `systemd-tmpfiles`.

## Update

```sh
ssh root@HOST sh /opt/feed-agent/deploy/setup.sh v2.1
```

The script stops the timer, waits for any run in progress, swaps the code and venv, and
restarts the timer. Only release tags are deployed; the host never tracks `main`.

# koss-connector — KOSS Desktop Connector

Lightweight desktop sync agent. It watches approved folders, filters secrets,
and sends file metadata and permitted text to KOSS-Lite.

## Install (KDE Ubuntu desktop)

```bash
tar -xzf koss-connector.tar.gz
cd koss-connector
chmod +x install.sh
./install.sh
```

`install.sh` copies the files to `~/.local/share/koss-connector`, creates a
virtual environment, installs `watchdog`, writes default config and systemd
user unit. It does not start the service.

## Configure

Edit `~/.config/koss-connector/config.json`:
- `api_url`: KOSS address. From a machine on the LAN use the reverse-proxy URL
  (for example `http://<koss-host>:8788`), from the KOSS host use
  `http://127.0.0.1:8787`.
- `roots`: folders to index. Defaults:
  `/opt/projects`, `/opt/scripts`, `~/Documents`, `~/Notes`.
  Add a folder by adding its path to the list.
- `excludes`: extra file or folder patterns to skip (matched on relative path,
  file name, or any path segment).

Put the connector token in `~/.config/koss-connector/env` (mode 600):

```
KOSS_CONNECTOR_TOKEN=<same value as KOSS_CONNECTOR_TOKEN in KOSS .env>
```

## Test and run

```bash
~/.local/share/koss-connector/venv/bin/python \
  ~/.local/share/koss-connector/agent.py once \
  --config ~/.config/koss-connector/config.json

systemctl --user enable --now koss-connector
journalctl --user -u koss-connector -f
```

## Commands

```
agent.py scan    # scan and queue only
agent.py once    # scan + push all queued batches
agent.py watch   # scan + push + watch + periodic push (service uses this)
agent.py status  # queue counts and dead items
agent.py retry   # move dead items back to pending
```

## Safety

The default exclude list skips `.env*`, keys, certificates, `.ssh`, `.gnupg`,
cloud credentials, browser profiles, `.git`, dependency and cache folders,
databases, and temp files. Files whose text looks like it contains a literal
secret (for example `sk-...`, private key headers, literal password/key
assignments) are sent as metadata only, never with content.

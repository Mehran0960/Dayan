# Dayan Rubino Termux route probe

This is a one-time, read-only network diagnostic for the existing Termux setup.

It reads the previously saved credentials from:
`~/.config/dayan-rubino-auth/credentials.json`

It tries four MAXRubika API-v1 endpoints per run, asks Rubino for a temporary one-byte upload session for the owned `OfferChin` profile, then sends a HEAD request to the signed media URL. It never uploads media bytes, posts content, or prints any authentication material or signed URL.

Run with the already-installed Dayan auth virtualenv:
```sh
curl -fsSL https://raw.githubusercontent.com/Mehran0960/Dayan/main/scripts/dayan_rubino_termux_probe.py -o "$HOME/dayan-rubino-termux-probe.py" && "$HOME/.cache/dayan-rubino-auth-venv/bin/python" "$HOME/dayan-rubino-termux-probe.py"
```

The cursor is persisted under `~/.cache/dayan-rubino-route-probe.json`, so subsequent executions continue across the 85 published API-v1 endpoints.

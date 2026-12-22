# Dayan Rubino network probe

A read-only Cloudflare Worker used by Dayan's delivery self-heal gate.

- `GET /` returns service identity.
- `GET /probe` tests fixed, public Rubino API and media-upload hostnames using HTTPS GET only.
- It does not accept a hostname from the caller, access credentials, request upload sessions, transmit media, or create posts.
- The self-heal workflow combines these results with independent HTTPS probes from its own runner. Rubino retries stay disabled until at least one known upload host answers.

Deployed endpoint: https://dayan-rubino-network-probe.m-hoseyni-6966.workers.dev/probe

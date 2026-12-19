const HEADERS = {
  "content-type": "application/json; charset=utf-8",
  "cache-control": "no-store, max-age=0",
  "x-content-type-options": "nosniff",
  "referrer-policy": "no-referrer"
};

function reply(body, status = 200) {
  return new Response(JSON.stringify(body), { status, headers: HEADERS });
}

export default {
  async fetch(request) {
    const url = new URL(request.url);

    if (request.method === "GET" && url.pathname === "/health") {
      return reply({
        ok: true,
        service: "dayan-aparat-key-vault",
        version: 2,
        mode: "public-diagnostics-only"
      });
    }

    return reply({ ok: false, error: "not_found" }, 404);
  }
};

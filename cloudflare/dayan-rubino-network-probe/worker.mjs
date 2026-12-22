const TARGETS = [
  { role: "upload", host: "scs448.iranlms.ir" },
  { role: "upload", host: "scs444.iranlms.ir" },
  { role: "upload", host: "scs413.iranlms.ir" },
  { role: "upload", host: "scs436.iranlms.ir" },
  { role: "api", host: "rubinog2c0.iranlms.ir" },
  { role: "api", host: "rubinog2c25.iranlms.ir" },
  { role: "api", host: "rubinog2c61.iranlms.ir" }
];

export default {
  async fetch(request) {
    if (request.method !== "GET") {
      return new Response("Method Not Allowed", { status: 405 });
    }
    const url = new URL(request.url);
    if (url.pathname !== "/probe") {
      return Response.json({
        ok: true,
        worker: "dayan-rubino-network-probe",
        endpoint: "/probe"
      });
    }

    const checks = await Promise.all(TARGETS.map(async ({ role, host }) => {
      const started = Date.now();
      try {
        const response = await fetch("https://" + host + "/", {
          method: "GET",
          redirect: "manual",
          signal: AbortSignal.timeout(9000),
          headers: {
            "User-Agent": "DayanRubinoNetworkProbe/1.0",
            "Range": "bytes=0-0",
            "Cache-Control": "no-store"
          }
        });
        return {
          role,
          host,
          reachable: true,
          http_status: response.status,
          elapsed_ms: Date.now() - started,
          ray: response.headers.get("cf-ray") || null
        };
      } catch (error) {
        return {
          role,
          host,
          reachable: false,
          error_type: error?.name || "Error",
          elapsed_ms: Date.now() - started
        };
      }
    }));

    return Response.json({
      ok: checks.some(item => item.reachable),
      source: "cloudflare-worker-egress",
      checked_at: new Date().toISOString(),
      checks
    }, { headers: { "Cache-Control": "no-store" } });
  }
};

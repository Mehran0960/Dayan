const PUBLIC_KEY_SPKI_B64 = "MIIBojANBgkqhkiG9w0BAQEFAAOCAY8AMIIBigKCAYEAvagP58pjpCjQkLDrAWeM8iqnudFkrfa/Pq3gyad5M3wTvuDEYlGwq5D701QG1vH6m9sOTVKV2e4V6xG6M+FyBq03m/FpuhYfkcqOGkjjNtqI5C+G85uV/Fapbk8dIGq1ZUfArBOVNgxmtjwgiJASQotn52VKor6KLIHz19qITI8OCaqlvFWOhHA93LuWtqKfTx9Kowx/w6I9tyA88O6Cq4DEaZ695phHSYLvVCMQlVHBR9ZZIJA5kDPEVbeKPZRtAfeuOJDmVPoPWifxmkSbGrRKNGeWmuPfnKOc4PK2Ms8li0fPYLnbjXtDNO7jHavsW8yoqbzSLfBuchLnBYV0YJRYfiA9vzp+qi/hTEluV8S8In1iSPTtsLSVMk6Z3zukcGvltv3895NLMcknoaTCcaMXrwTKR6so4zgItTzznlsTp+0T6IGdgXqed40GUO42OfsuBTWfR7qlm6F3od3fR1vEkvEPVSxiGElIC15XDDWenBYG3w9hnWWWlDSunjBhAgMBAAE=";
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

    if (request.method === "GET" && url.pathname === "/public-key") {
      return reply({
        ok: true,
        algorithm: "RSA-OAEP-256",
        format: "spki",
        public_key_spki_b64: PUBLIC_KEY_SPKI_B64
      });
    }

    return reply({ ok: false, error: "not_found" }, 404);
  }
};

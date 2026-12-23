// Holder Faceit-nøglen skjult og husker, hvilken kamp der er i gang.
//   POST /faceit   webhook fra Faceit (kræver headeren X-Webhook-Secret)
//   GET  /current  { match, map } til siden
import { DurableObject } from "cloudflare:workers";

const START = new Set(["match_object_created", "match_status_configuring", "match_status_ready"]);
const END = new Set(["match_status_finished", "match_status_cancelled", "match_status_aborted"]);
const MAX_AGE = 3 * 60 * 60 * 1000; // hvis Faceits slut-besked aldrig når frem

export class Current extends DurableObject {
  async event(name, id) {
    const cur = await this.ctx.storage.get("cur");
    if (START.has(name) && cur?.match !== id) await this.ctx.storage.put("cur", { match: id, map: null, at: Date.now() });
    if (END.has(name) && cur?.match === id) await this.ctx.storage.delete("cur");
  }

  async get() {
    const cur = await this.ctx.storage.get("cur");
    if (!cur || Date.now() - cur.at > MAX_AGE) return { match: null, map: null };
    if (!cur.map) {
      const r = await fetch(`https://open.faceit.com/data/v4/matches/${encodeURIComponent(cur.match)}`, {
        headers: { Authorization: `Bearer ${this.env.FACEIT_API_KEY}` },
      });
      if (!r.ok) throw new Error(`Faceit svarede ${r.status}`);
      cur.map = (await r.json()).voting?.map?.pick?.[0] ?? null;
      const now = await this.ctx.storage.get("cur");
      if (cur.map && now?.match === cur.match) await this.ctx.storage.put("cur", cur);
    }
    return { match: cur.match, map: cur.map };
  }
}

export default {
  async fetch(req, env) {
    const { pathname } = new URL(req.url);
    const current = env.CURRENT.get(env.CURRENT.idFromName("markus"));

    if (req.method === "POST" && pathname === "/faceit") {
      if (!env.WEBHOOK_SECRET || req.headers.get("X-Webhook-Secret") !== env.WEBHOOK_SECRET) return new Response("Nej", { status: 401 });
      const body = await req.json().catch(() => null);
      const id = body?.payload?.id;
      if (typeof body?.event !== "string" || typeof id !== "string") return new Response("Ukendt format", { status: 400 });
      await current.event(body.event, id);
      return new Response("OK");
    }

    if (req.method === "GET" && pathname === "/current") {
      const headers = { "Access-Control-Allow-Origin": env.SITE_ORIGIN, "Cache-Control": "no-store" };
      try {
        return Response.json(await current.get(), { headers });
      } catch (e) {
        console.error(e);
        return Response.json({ error: "Faceit svarer ikke" }, { status: 502, headers });
      }
    }
    return new Response("Findes ikke", { status: 404 });
  },
};

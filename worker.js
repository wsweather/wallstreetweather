// Wall Street Weather trigger: starts the GitHub workflows at the exact minute, on New York time.
//
// GitHub's own scheduler often starts runs an hour or more late. Runs started through the
// GitHub API ("workflow_dispatch") begin right away, so Cloudflare's Cron Triggers press the
// button for us. GitHub's own (later) schedule stays on as a backup; nothing ever posts twice.
//
// Post times, New York time all year (the Worker checks the New York clock, so daylight saving
// is handled here; Cron Triggers run on UTC, so each one fires at both possible UTC hours):
//   daily    16:45  Mon-Fri, after the close            (23:45 Helsinki)
//   weekly   09:00  Saturday                            (16:00 Helsinki)
//   monthly  08:00  days 1-7; posts on the first trading day, before the US open (15:00 Helsinki)
//
// Cloudflare settings for this Worker:
//   Variables and Secrets:  GH_TOKEN  (secret)  GitHub fine-grained token, this repo only, Actions: read and write
//                           TEST_KEY  (secret)  any long random text, for the test address below
//   Triggers > Cron Triggers (Cloudflare numbers weekdays 1 = Sunday, so use names):
//     45 20,21 * * mon-fri
//     0 13,14 * * sat
//     0 12,13 1-7 * *
//
// Test during the day (starts a DRY run, nothing is posted):
//   https://<your-worker>.workers.dev/test?key=<TEST_KEY>&job=daily     (or weekly, monthly)

const REPO = "wsweather/wallstreetweather";

const JOBS = {
  daily:   { ny: "16:45", file: "pulse.yml",  inputs: {} },
  weekly:  { ny: "09:00", file: "recaps.yml", inputs: { x_kind: "weekly" } },
  monthly: { ny: "08:00", file: "recaps.yml", inputs: { x_kind: "monthly" } },
};

function newYorkTime(date) {
  const parts = new Intl.DateTimeFormat("en-US", {
    timeZone: "America/New_York", hour: "2-digit", minute: "2-digit", hourCycle: "h23",
  }).formatToParts(date);
  const get = type => parts.find(p => p.type === type).value;
  return `${get("hour")}:${get("minute")}`;
}

async function dispatch(env, job, extra) {
  const res = await fetch(`https://api.github.com/repos/${REPO}/actions/workflows/${job.file}/dispatches`, {
    method: "POST",
    headers: {
      "Authorization": `Bearer ${env.GH_TOKEN}`,
      "Accept": "application/vnd.github+json",
      "X-GitHub-Api-Version": "2022-11-28",
      "User-Agent": "wsweather-trigger",
    },
    body: JSON.stringify({ ref: "main", inputs: { ...job.inputs, ...extra } }),
  });
  if (res.status !== 204) throw new Error(`GitHub answered ${res.status}: ${await res.text()}`);
}

export default {
  // Cron Triggers: each fires at two UTC hours; only the one that matches New York time runs a job
  async scheduled(controller, env, ctx) {
    const at = new Date(controller.scheduledTime);
    const ny = newYorkTime(at);
    const job = Object.values(JOBS).find(j => j.ny === ny);
    if (!job) return;   // the other UTC hour of the pair: not this season
    const utcCron = `${at.getUTCMinutes()} ${at.getUTCHours()} * * *`;   // for the delay log
    // "auto": post live only if the repo variable X_POST_LIVE is "true" (your on/off switch)
    await dispatch(env, job, { x_mode: "auto", scheduled_for: utcCron });
  },

  // Test address: starts a dry run of one job, with force, so it renders whatever the day
  async fetch(request, env) {
    const url = new URL(request.url);
    if (url.pathname !== "/test") return new Response("Wall Street Weather trigger", { status: 200 });
    if (!env.TEST_KEY || url.searchParams.get("key") !== env.TEST_KEY) return new Response("Not allowed", { status: 403 });
    const job = JOBS[url.searchParams.get("job")];
    if (!job) return new Response("Use job=daily, weekly or monthly", { status: 400 });
    try {
      await dispatch(env, job, { x_mode: "dry-run", x_force: "true" });
      return new Response(`Started a dry run of ${job.file} on GitHub. Check the Actions tab.`, { status: 200 });
    } catch (e) {
      return new Response(String(e), { status: 502 });
    }
  },
};

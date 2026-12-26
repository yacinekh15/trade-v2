# Vercel deployment

1. Upload/push this folder as the new version; keep the previous project/archive untouched.
2. Vercel detects `api/index.py` as the Python function and the root `index.html` as the dashboard.
3. Add environment variables in Vercel if Telegram or Upstash is required.
4. Verify `/api/health` after deployment.
5. Open the dashboard and run a single manual scan first.
6. If desired, enable **Auto-scan every 60s**. This is browser-driven; there is no cron or GitHub Action.

The browser scans coins in batches of 40. This keeps each serverless request bounded instead of asking one Vercel invocation to process the entire 242-coin universe.

## Render (free, Python) — used while Vercel Hobby is paused
1. render.com → sign in with GitHub → New → Blueprint → pick `yacinekh15/trade-v2` (uses `render.yaml`: Frankfurt, free plan).
2. Fill the secret env vars it asks for, copied from Vercel → Settings → Environment Variables:
   UPSTASH_REDIS_REST_URL, UPSTASH_REDIS_REST_TOKEN, TELEGRAM_BOT_TOKEN, TELEGRAM_CHAT_ID, ADMIN_PASSWORD.
   Same Upstash database = all settings, signals, tracker and paper account carry over.
3. cron-job.org: change the URL to `https://<your-service>.onrender.com/api/auto-scan`, every 5 minutes
   (this also keeps the free service awake: it sleeps after 15 min without requests).
4. Open the new site → 📜 Signals → "Connect Telegram buttons" (moves the bot's buttons to the new address).

# redgif_telegram_fetcher

Setup

1. In @BotFather, run /setinline for your bot and give it a placeholder text. Inline mode won't work until you do.
2. Deploy as before. render.yaml and the env vars (BOT_TOKEN, optional ALLOWED_USERS) are unchanged.
3. Set up a keep-alive ping, for example UptimeRobot hitting your Render URL every 5 minutes. I switched from webhooks to polling, so a sleeping instance can't wake itself. Inline queries also have to be answered within a few seconds, so a cold start would make them fail. One always-on free service fits within Render's monthly free hours.

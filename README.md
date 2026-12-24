# Listing Runner

Runs the Reverb and Etsy Excel bots for the **Auto Bot** page in SellerPilot Hub.
The server is the master; each laptop runs this one runner.

## One-click laptop
One laptop for one account (AMH, WMS, ...), for its Reverb and its Etsy jobs. Nothing to type.

1. In the app: Auto Bot, Laptops, **Download setup** next to the account. Double-click the file on that laptop.
   It installs Python, the libraries, Chrome (when missing), this runner and both listing bots in
   `%USERPROFILE%\SellerPilotListingBot`.
2. Chrome opens with a Reverb and an Etsy tab. Sign in to both once. This is the bots' own Chrome, not your normal one.
3. The bot starts, and from then on it starts with Windows. Desktop icons: **Listing bot** and **Listing bot sign in**.

How it works:
- The bot opens Chrome and the shop by itself. When a shop wants a sign-in or shows a check, it beeps, the Auto Bot page
  says "Needs you", and it goes on by itself after you finished it in that window. It never solves a captcha.
- There is no VPN on such a laptop: it uses its own internet connection.
- `laptop_update.py` gets the newest runner and bots from the app (their `main` on GitHub), only between two jobs.
- Settings: `app\runner\ingest.env` and `stores.json`, written by setup. Outside the `app` folder, so never touched by an
  update: `chrome` (sign-ins), `data` (which listing belongs to which SKU), `python`.
- Laptop restarted during a job: the rows that were finished are sent when the bot starts again.
- A new setup file for the same account stops the laptop that had the account before.

Files: `setup\listing.ps1`, `setup\common.ps1`, `listing_setup.py`, `laptop_update.py`.
Tests: `python -m unittest test_poller test_one_click`.

## Setup by hand
1. Copy this folder to the laptop, for example `C:\Listing Runner`.
2. On the server, make one token per laptop, with its stores and no owner, so every user's jobs for
   those stores run on it (Etsy and Reverb both):
   `python manage.py create_ingest_token --label worker-1 --scopes reverb etsy --stores IQ IQR`
   This is done once. The laptop takes the oldest waiting job for its stores; while it is busy,
   new jobs for those stores show as pending on the Auto Bot page.
3. Copy `ingest.env.example` to `ingest.env` and set `INGEST_TOKEN`, `REVERB_BOT_DIR` and `ETSY_BOT_DIR`.
4. `pip install requests`, then double click `start.bat`. Leave the window open.

## Any laptop for any store
Make the token without `--stores` and any laptop can take any store's job:
`python manage.py create_ingest_token --label worker-1 --scopes reverb etsy`
- The laptop needs each store's entry in its `stores.json`, the store's Chrome profile logged in once,
  and its VPN connection.
- Each poll tells the server which stores this laptop can run (in `stores.json` with the profile folder
  present), so the server never gives it a store it cannot run. If a job still arrives for one, the runner
  fails it with a message saying what to add.
- The server runs one job per store at a time (Reverb and Etsy count together, they share the
  store's profile and IP). A second job for that store waits; other stores' jobs go ahead.
  A claim older than 12 hours stops holding its store.

## What it does
- Polls `GET <INGEST_BASE_URL>reverb/next-job/` and `etsy/next-job/`.
- Downloads the job's Excel to `jobs\<job id>\`.
- Runs the bot as `python <script> <excel> [--store X]` in its own console window.
- When the bot stops (finished, captcha timeout, error), uploads the newest
  `Created/Remaining` or `Updated/remain-to-update` files the bot wrote and marks the job complete.
- Every 5 seconds it tells the page how far the bot is and checks the job. If it was cancelled or deleted on the page,
  it stops that bot's Python and the Chrome on the bot's debug port. The runner keeps running.

The bots, `stores.json`, Chrome profiles and VPN settings are not changed.

`python poller.py --once` handles one job and exits (for testing).

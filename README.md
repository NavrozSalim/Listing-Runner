# Listing Runner

Runs the Reverb and Etsy Excel bots for the **Auto Bot** page in SellerPilot Hub.
The server is the master; each laptop runs this one runner.

## One-click laptop
A laptop for one account (AMH, WMS, ...) or for several, for their Reverb and Etsy jobs. Nothing to type.

**Several accounts on one laptop:** close the "Listing bot" window, then run the setup file of the next account on the same
laptop and say Yes to "Add AMH to it too?". The accounts that are there stay. Each account has its own marketplaces, IP, Chrome
and sign-ins (`stores-<account>.json`; the first laptops have `stores.json`). The bot does one job at a time and the
accounts take turns. Before each job it closes the bot's Chrome and turns off the IP of the other accounts
(`listing_setup.py prepare`); when that does not work, the job does not start. An account that gets a new setup file for
another laptop, or that is removed on the page, stops here and the others go on.

1. In the app: Auto Bot, Laptops, **Download setup** next to the account. Double-click the file on that laptop.
   It installs Python, the libraries, Chrome (when missing), this runner and both listing bots in
   `%USERPROFILE%\SellerPilotListingBot`.
2. Setup asks **which marketplaces** you can sign in to now (Reverb, Etsy). The laptop takes no jobs of the one you leave
   out. Each time you start the bot it asks if you want to sign in to that one; without an answer it starts after 30 seconds.
3. Setup asks **which IP**: it lists the SoftEther connections of the laptop, connects the one you choose, shows the IP
   the laptop has then, and asks if it is right. "No VPN" uses the laptop's own internet.
4. The bot works in its own Chrome, named "AMH listing bot". It opens empty the first time: you sign in once (step 5).
   Chrome does not let a program work in a profile of the normal Chrome (since version 136,
   https://developer.chrome.com/blog/remote-debugging-port). When an older listing bot is on the laptop, setup asks
   **which login profile**, because the profiles of that bot can be used with their sign-ins.
5. Chrome opens the marketplaces you chose. Signed in already: it closes by itself. If not, sign in once.
6. The bot starts, and from then on it starts with Windows. Desktop icons: **Listing bot** and **Listing bot sign in**.

How it works:
- The bot opens Chrome and the shop by itself. When a shop wants a sign-in or shows a check, it beeps, the Auto Bot page
  says "Needs you", and it goes on by itself after you finished it in that window. It never solves a captcha.
- Before a job opens a shop, the bot connects the chosen SoftEther connection and checks the IP. On another IP the job
  stops and no shop is opened. The connection stays on after the job, and other SoftEther connections are turned off.
- Another marketplace, IP or profile later: double-click **Listing bot sign in**. It asks them again (with several
  accounts it first asks which one), not while a job runs.
- Setup asks before it adds an account to a laptop that already runs another one. Do not run the old Listing Runner
  on the same laptop: two bots would change the IP under each other.
- `laptop_update.py` gets the newest runner and bots from the app (their `main` on GitHub), only between two jobs.
- Settings: `app\runner\ingest.env` and `stores*.json`, written by setup. Outside the `app` folder, so never touched by an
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

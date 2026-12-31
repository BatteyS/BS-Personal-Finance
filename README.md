# Personal Finance

A monthly check of your money from three bank exports: Fidelity, Bank of America and Amex. Once a month you drop the CSV files into a page on your own computer, and it answers:

- **Did money reach your brokerage account?**
- **Are your 401(k), Roth IRA and HSA on pace to max out this year?**
- **Did you spend less than you earned?**

Green when all three hold, red with the reason when one doesn't. Below the answer: where the month went (a ring of spending by category, with each category's biggest line items), brokerage so far this year, a twelve-month trend, and the transactions still waiting for a category. A budget tab rebuilds your monthly budget from your salary, with federal, Illinois and payroll taxes worked out, and a Budget vs actual tab sets it against what you spent.

Everything stays on your machine: your transactions, budget and rules live in a `data/` folder that git never tracks. (The S&P 500 line asks Yahoo Finance for one fund's prices; see **All in S&P 500** below. Bank feeds, off until you set them up, bring your data in through two services; see [Bank feeds](#bank-feeds-optional).)

## Get started

### On a Mac

Open Terminal (in Applications, then Utilities), paste this line, and press Return:

```bash
/bin/bash -c "$(curl -fsSL https://raw.githubusercontent.com/BatteyS/BS-Personal-Finance/main/install.sh)"
```

It installs what's missing, all of it into your own home folder: Apple's Command Line Tools (for git), [uv](https://docs.astral.sh/uv/) (which runs Python), your copy in `~/personal-finance` with its packages, and **Personal Finance** on your Desktop. It asks for no password itself (Apple's window for the Command Line Tools may), and when it finishes, the page is open in your browser. It needs macOS 13 (Ventura) or newer, and running it again is safe: what's done is skipped.

From then on, double-click **Personal Finance** on your Desktop whenever you want the page. It opens in your browser with no Terminal window, and stops by itself twenty minutes after you close its last tab. It also answers the link `bs-personal-finance://launch`, which the **Launch** button on [seanbattey.com](https://seanbattey.com/apps/) uses. One set up before v1.25 learns that link the next time you open it: macOS asks whether Personal Finance may use your Desktop folder, where it lives, and Allow lets it. From a terminal, `sh launch.sh` does the same, and `sh launch.sh --stop` stops it.

### On Windows

Open PowerShell (in the Start menu, type PowerShell, then press Enter), paste this line, and press Enter:

```powershell
irm https://raw.githubusercontent.com/BatteyS/BS-Personal-Finance/main/install.ps1 | iex
```

It installs what's missing, all of it for you alone and with no administrator rights: git (Git for Windows from winget, or MinGit where winget can't), [uv](https://docs.astral.sh/uv/), your copy in `%USERPROFILE%\personal-finance` with its packages, and **Personal Finance** in the Start menu and on your Desktop. When it finishes, the page is open in your browser. It needs Windows 10 or 11, and running it again is safe: what's done is skipped. What it ran is in `%LOCALAPPDATA%\Personal Finance\Personal Finance install.log`.

From then on, click **Personal Finance** in the Start menu or on your Desktop whenever you want the page. It opens in your browser with no window of its own, and stops by itself twenty minutes after you close its last tab. It also answers the link `bs-personal-finance://launch`, which the **Launch** button on [seanbattey.com](https://seanbattey.com/apps/) uses. From a terminal in your copy, `.venv\Scripts\python.exe launch.pyw` does the same, and `.venv\Scripts\python.exe launch.pyw --stop` stops it.

### On Linux, or by hand

With git and [uv](https://docs.astral.sh/uv/):

```bash
git clone https://github.com/BatteyS/BS-Personal-Finance.git ~/personal-finance
cd ~/personal-finance
uv run streamlit run dashboard.py --server.address localhost
```

The page opens at http://localhost:8501.

Whichever way you install it, until you set it up, the page runs on example accounts and an example budget, and says so.

### Set it up

The quickest start is to import an export from your bank: the first time, the page asks which account it's for and learns the file's layout (see **Other banks** below), and sets up your accounts as you go. For the rest, or to describe everything at once:

1. **Your accounts.** Copy `accounts.example.toml` to `data/accounts.toml` and make it describe your own accounts: which Fidelity accounts you have (as the Account column of Fidelity's export names them), which count toward the 401(k), Roth IRA and HSA limits, how often you're paid, and which accounts you move money between. The file explains each field.
2. **Your budget.** Run `uv run budget.py --interview`. It asks for your salary, contributions, tax settings and each monthly budget line, and writes `data/budget.toml`. Run it again any time; your answers are the defaults, and comments and fields of your own in the file stay (if its layout doesn't allow that, it says so before it asks to save). Or change them on the page: the Budget and Assumptions & taxes tabs each have an Edit switch, and a save shows on every tab at once. Budget's Edit has four sections, each with its own Save: **Lines** (one group at a time: amounts, order with the No. column, a line's group, class, source and compared-with category, new rows, and a Remove tick), **Groups** (rename, reorder or remove whole groups, add a group with its first line, or add back anything from the starter set, `budget.example.toml`), **Adjustments** and **Classes** (rename, reorder or add classes; Surplus stays). Everything starts as the example has it, and nothing in it is locked, calculated lines included.

   **Each January**, update the taxes and limits on the Assumptions & taxes tab (or in the interview): the 401(k), Roth IRA and HSA limits, the standard deduction, the federal brackets, the Social Security wage base, and Illinois's rate and exemption. Nothing updates them for you: until you do, a 2027 budget is worked out with 2026's taxes. Medicare is the plain rate; the extra 0.9% on wages above $200,000 is left out, so above that your real take-home is a little lower.

   To raise or lower a line in some months, add an adjustment: pick the line, the months (and a year, or leave it blank for every year), set the amount, add a dollar amount or change it by a percent, and choose where the money comes from: **From surplus**, or **Keep the year's total**, which takes it from the line's other months (Gifts at $300 in November and December, the other ten months lowered to pay for it). With adjustments the Budget tab gains a Year picker and a Month by month table, and flags any month that would spend more than your gross pay. Switching section, or turning Edit off, drops edits you haven't saved.
3. **Your rules.** Rules sort transactions into categories (`COSTCO` → groceries). They live in `data/rules.csv`, created from `rules.example.csv` the first time, and you add more from the page as new merchants show up. When no category fits, add your own under **Categories** in the sidebar: a name, and whether it counts as spending or income. The Uncategorized table, the budget and the totals use it at once.
4. **Finer detail.** Under **Categories**, a category can have subcategories (`utilities/electric`): rules and budget lines can name them, they show under their category in Where the month went, Budget vs actual and the income statement, and they never change a total. A rule can also say which account it is for and the amount it covers, without the sign (turn on **More: account and amount** above the Uncategorized table, or fill `account`, `min` and `max` in `rules.csv`), so `COSTCO` under $80 can be gas and the rest groceries. The first rule that matches decides, so save the narrower rule first (to narrow a rule you've already saved, edit `rules.csv`). When one charge covers several things, select its row under Where the month went, or pick it in **Itemize a row** under the Uncategorized table, and itemize it: lines with a category and an amount each, which must add up to the charge. They are kept in `data/splits.csv`.
5. **Receipts.** A receipt says what a card charge was for, and never adds money. Every few months, request your data from Amazon (Account, Request your data, Your Orders), and when its email arrives, drop the zip into the inbox (or the sidebar uploader) without unpacking it. If your browser has unpacked it, as Safari does, take `Order History.csv` from the folder `Your Amazon Orders`. The import panel says how many charges matched, how many were paid another way (a gift card, say) and lists any order that found no charge (those from before your first imported transaction as one line with their count). The items then show under their own categories in Where the month went, and the month's total doesn't change. Items no rule covers appear under **Items without a rule**, below Uncategorized: tick each one, check its pattern and category, and save them, as you do for Uncategorized (they go to `data/item_rules.csv`, created from `item_rules.example.csv`). For a paper or PDF receipt, select the charge's row, itemize it, tick **From a receipt**, type the items with the tax, shipping and discount, and attach the file if you like. Another store's order-history CSV can be taught like any file: choose that it is a receipt. A row you itemize by hand overrides its receipt.

## On a server

The page can run in a container on a home server too, so the server can be headless and the Mac can sleep. It sits behind a reverse proxy such as Caddy that answers only your home network (for example over a VPN like WireGuard): that access rule is the only guard, there is no login page, and the page's port is published to the proxy and to nothing else. With Docker on the server, a reverse proxy and a clone of this repository:

1. Copy `deploy/env.example` to `.env` beside `docker-compose.yml` and fill it in: the address the page's port is published on (`127.0.0.1:8501` for a proxy on the same host, the host's home-network address for a proxy in a container), the name the page is reached by (for example `finance.example.com`), your time zone (`FINANCE_TZ`, US Central unless you set it) and where the data folder lives. The data folder must belong to user id 1000, which the page runs as.
2. **Moving from a laptop?** Bring its whole data folder, before the first start. Balances you typed with **Record a balance** live only in `finance.db`, so importing the exports again would lose them. First stop every page on the laptop (`uv run phone_cleanup.py` if phone access was ever on, and close the page). Then copy the folder from your copy on the laptop, leaving out `inbox` and `phone.json`; the leading `/` keeps each exclusion to the top of the folder:

   ```bash
   rsync -a --exclude /inbox --exclude /phone.json data/ your-server:finance-data/
   ```

   On the server, move it into the data folder and give it to user id 1000: `sudo cp -a ~/finance-data/. <the data folder>/ && sudo chown -R 1000:1000 <the data folder>`. From then on the server's copy is the one that changes. Once the page answers on the server (step 4), tell the laptop's copy where it went, so Personal Finance on the Desktop opens it there instead of starting a page on the old copy. On a Mac, in your copy's folder:

   ```bash
   echo https://finance.example.com > data/server.url
   ```

   On Windows, in PowerShell: `Set-Content data\server.url https://finance.example.com`. Delete `server.url` to use the laptop's page again.
3. Point the reverse proxy at the page's port, with its rule that only the home network gets an answer, and let websockets through, which the page needs. Then run `docker compose up -d --build`.
4. Open the address from a device on your home network. A new data folder starts empty: import your exports by upload in the page's sidebar.

The sidebar's **Update** button doesn't appear in a container; to update, pull and run the same command. The data folder is never touched by an update, and it holds every export and `finance.db`, so back it up the way you would the laptop's.

### Send positions to analyst-desk (optional)

analyst-desk is a program of the author's own, for following investments; this page doesn't need it. If you also run it, with its `desk receive` service, on another computer, one upload of a Fidelity positions download here is enough. Put two files in the data folder: `desk.url`, one line with the address `desk receive` listens on (`http://<that computer>:<port>/positions`), and `desk.token`, a copy of the token that service made (copy the file; don't open or paste it). Without `desk.url` nothing is ever sent.

After an import, the line under the file says what happened, for example **Sent to analyst-desk: 14 positions in 4 accounts as of Nov 7.** What leaves is a message built field by field: the day and, for each holding in a brokerage, retirement or health savings account, a label made from the account's kind (Brokerage, 401(k), Roth IRA, IRA, HSA), the symbol, quantity, price, value and cost basis. Never account numbers or names, descriptions, the other columns, the file, cash management accounts or anything from a bank or card. A symbol that isn't a ticker, option or CUSIP goes as OTHER1, OTHER2.

Nothing is sent when something looks like an account number, a needed column is gone, the file has no date, a Current Value in an investment account can't be read, another file of the same day couldn't be imported, or an account isn't set up yet (click **Add them**, and save the form that opens at the top of the page). If the other computer doesn't answer, the message waits in the data folder and goes again when you next open the page, or on **Send now**. The same file twice changes nothing there, and a later upload of a day replaces that day. It is plain HTTP, for your home network only. The page has no sign-in, so anyone who can upload a file here can change what analyst-desk shows.

## Bank feeds (optional)

The page can get its bank data by itself instead of from files: Fidelity through [SnapTrade](https://snaptrade.com/personal), and your bank and card through [SimpleFIN Bridge](https://beta-bridge.simplefin.org). Both only read. A small program, `feeds.py`, asks them once a morning and puts ordinary files into the page's inbox, which the page imports the next time you open it. Files you download by hand still work, and a transaction that comes both ways counts once.

**Who sees what.** You sign in to your bank on the services' own pages, never here. SnapTrade then sees your Fidelity accounts, positions and transactions; SimpleFIN, with the company it gets its data from, sees those of the bank and card you connect. Neither gets anything from this page. Their keys are kept in `feeds.toml` in the data folder, readable only by its owner: whoever has that file can read those accounts, but not move money.

1. Make an account at each service and connect your bank there. At SnapTrade, turn on two-factor sign-in and make a personal API key. At SimpleFIN, make a setup token.
2. Hand over the keys. Each command asks for its key without showing it:

   ```bash
   uv run feeds.py connect simplefin
   uv run feeds.py connect snaptrade
   ```

   On a server, write `docker compose exec feeds /app/.venv/bin/python feeds.py` in place of `uv run feeds.py`, here and below.
3. `uv run feeds.py match` lists the accounts at each service and asks which of yours each one is. This screen shows names, so keep it to yourself.
4. `uv run feeds.py compare` holds what the services have against what you've imported from files: how many rows are in both, and whether signs, dates, categories, balances and holdings agree. It prints no names, amounts or merchants, and changes nothing but a sign that is clearly the wrong way round, which it says.
5. `uv run feeds.py on` starts them, each account from a week before its last transaction on the page. `off` stops them. Either takes account keys from `accounts.toml` to do only those.

On a server, the second container (`feeds`) fetches from about 6 in the morning, and up to three more times that day when something failed. On a laptop, run `uv run feeds.py fetch` when you want one. The page's sidebar says when the last good fetch was, and what to do when a bank needs a new sign-in; `uv run feeds.py status` says the same. If you delete a connection and make a new one, its accounts have new ids: run `match` again and pick the same account, which keeps its settings.

Fidelity's positions come as one file for all its accounts, or not at all when one of them is missing that day. Pending charges never come; they arrive once posted.

## Updating

**Personal Finance** on the Desktop brings your copy up to date each time it starts the page, so you normally run the newest version without doing anything. An update is a fast-forward of your copy to the newest release: it never writes over a change of yours, and skips quietly when you're offline. If the repository's history was ever rewritten, a copy with no commits of its own moves onto the new history, and the old one is kept as a branch named `before-rewrite-<commit>`. Versions are numbered after the change they were published for, v1.20 and so on, and each is a release at [github.com/BatteyS/BS-Personal-Finance/releases](https://github.com/BatteyS/BS-Personal-Finance/releases).

The sidebar names your version to the right of the SB monogram: "v1.40", with "+3" when your copy has three commits of its own since, and "edited" when you've changed its files. When a newer one is out, the sidebar shows an **Update** button. The page then restarts itself on the new version and comes back in a few seconds (if something else started it, such as `streamlit run` by hand or Flightdeck, another program of the author's own, it says to restart it there). A page that was running while its copy was updated some other way, such as a pull in Terminal or Flightdeck, notices on its next click and offers a **Restart** button in place of the page. Running the installer again does the same, from Terminal:

```bash
cd ~/personal-finance && sh install.sh
```

or on Windows, from PowerShell:

```powershell
cd ~\personal-finance; powershell -ExecutionPolicy Bypass -File install.ps1
```

A copy from before December 2026, when the repository's history was rewritten, can't follow that by itself, and neither can the installer in it. If yours stays on its old version, paste the one line for your computer from [Get started](#get-started) again: it fetches the newest installer, which brings the copy in `personal-finance` in your home folder up to date and leaves your data folder alone.

**Phone access was removed (18 Dec 2026).** Phone access ran the page on your Mac all the time and reached it from your phone through Tailscale. When a copy that had it on updates, the next launch or installer run takes it down once: it turns off the Mac's Tailscale address for the page (only if it still points at this page's own port), stops the LaunchAgent that kept the page running, and does nothing at all on a Mac that never had it. You can run it by hand with `cd ~/personal-finance && uv run phone_cleanup.py`; it is safe to run again. The page now stops by itself twenty minutes after its last tab closes, as it does without phone access. The icon on your phone's home screen pointed at the Mac's old address and no longer opens anything: delete it. To have the page on your phone again, run it [on a server](#on-a-server) and add the server's address to the home screen. `sh install.sh --phone` is no longer an option.

An update never writes over a change of yours: a copy whose files you've edited is left as it is, and says so. A file the update brings that your folder already has is taken over only when it's the very same file; otherwise the update stops and names it. From a terminal, `uv run updates.py` says whether there's a newer version, and `uv run updates.py update` brings it in.

## Each month

1. **Export four CSV files.** Three carry activity, each from about six weeks back through today (overlaps are fine, since repeated rows are skipped); the fourth carries today's balances:
   - Fidelity: Activity & Orders → History, **All accounts**
   - Fidelity again: Portfolio → Positions → **Download**, for Net worth
   - Bank of America: your checking account
   - Amex: your card's activity

   Their CSV files don't say which account they are for. With a second Bank of America checking or savings account, or a second Amex card, among your accounts, the page asks which one each file is for, every time, so in the inbox such a file waits in `held` until you answer. Add the second one before you import its file, or its rows are mixed into the first.
2. **Import them.** Save them into the inbox (**Finance inbox** on your Desktop, `data/inbox` in your copy; on a server, upload them in the sidebar instead) and open the page: it imports them by itself and empties the inbox. A file it can't import waits in the inbox's `held` folder, with a note saying why; **Try held files again** in the sidebar retries it. Or drop the files into the sidebar and click Import.
3. **Read the verdict,** then sort what is listed under **Between your accounts** (see below) and clear **Uncategorized**: one table lists every new merchant. Tick **Save** on each, check the suggested pattern and the category (some come prefilled, and **Why** says where the guess came from), and save them all at once. If no category fits, add one of your own under **Categories** in the sidebar. Every save re-sorts all your months.
   Amex can include its own category in the download: tick the option to include additional transaction details when you export. Map each Amex category to one of yours once, under **Map Amex's categories**, and it's prefilled from then on. It's only a suggestion: your rules still decide.
4. **Glance at Net worth.** Each Fidelity account should carry the positions file's date, and Bank of America its last posted day. A card or loan you've typed a balance for follows its transactions from there; type a fresh one if it has drifted.

**Finance mode.** The **Personal | Finance** toggle at the top right reads the same data as statements, each beside the period before: a balance sheet as of a month, quarter or year end (assets, liabilities and net worth, each line opening to its accounts); an income statement for the period on a cash basis (take-home pay, employer money and dividends in, spending by category out, net of refunds); and a cash flow that reconciles the two. The cash flow's last line is zero when every transaction is categorized and every transfer matched within the period, and otherwise the size of what's missing: a transfer whose two sides are dated on either side of the period's start or end, an export you haven't imported, a typed balance the transactions disagree with. The page remembers the mode in its address (`?mode=finance`), so a bookmark or the phone's home-screen icon reopens where you left it. Only complete periods are offered; **Year to date** is how the current year reads.

**Net worth.** The second tab shows what every account held at the end of each month, and today once you've imported a balance from this month (a positions download from the 28th shows at once, rather than when the month ends), as a line each beside net worth's gold line; a pill per line shows or hides it, and the axis fits the lines shown. It splits each month's change into what the market did and what you did. Balances come from Bank of America's export (its running balance), from the Fidelity positions download (every Fidelity account's value on one day), from another brokerage's OFX or QFX download when it lists positions (map its account once with **Teach this file**), and from **Record a balance** on the tab for anything else: a card's statement balance, a loan, an HSA held elsewhere. A card or loan is recorded as what you owe. Cash, cards and loans are brought to each month end by their transactions, so one typed balance carries a card from then on; an investment account shows a real reading taken within a week of the month end (less any money put in after the month ended, which counts in the next month), or its last reading with the date it was taken; money put in or taken out between a reading and a later month end is counted.

**All in S&P 500.** When the history has a start day (under the chart: **Start the history on**), a dashed line shows what your net worth would be had every dollar in your accounts been in FXAIX, Fidelity's S&P 500 fund, since that day. Money goes in the day it arrives and comes out when you spend it, dividends are reinvested, and cards and loans stay as they are. Its pill turns it off. For this line only, the page asks Yahoo Finance for the fund's prices, about once a day: Yahoo sees the fund's name, the days and your internet address, and nothing about your money. Import Fidelity's history too, not only the positions: a contribution to a 401(k) is only seen there, and a transfer from your bank to a Fidelity investment account counts as money spent until its other side is imported. Without a start day the page asks nothing.

**Starting the history later.** If the older months are wrong, for instance because new accounts were funded from old ones and the estimates give them a past they never had, open **Start the history on a later day** under the chart, pick a day (the newest positions download's is suggested) and **Save**. The tab and Finance's balance sheet then show nothing from before that day. An account with no reading since still counts, with its last value and that value's date; if it was already empty on the start day, record a balance of 0 with that date. Nothing is deleted, spending and imports don't change, and **Show everything again** brings it all back. It is kept as `[net_worth] start` in `data/accounts.toml`.

Under the accounts, **Holdings** opens each investment account to what it held on that reading's day: symbol, description, shares, price, value, cost basis and gain, largest first, with a total that is the account's balance above, or a line that names the money that moved between that reading and the month's end, which that balance counts when the reading came first and leaves out when it came after. Fidelity's download carries cost basis; OFX doesn't, so an OFX account's cost basis and gain are blank. A typed balance has no holdings.

To fill in the months before your first balances, import activity history going back as far as you like (Fidelity's History for All accounts, and Bank of America's and Amex's activity), alongside a positions download or after it. Cash and cards are worked back exactly from their balances. An investment account's earlier months are estimated, as its first reading less the money put in since, as if the market stood still. They're labeled "est. from" that reading's date and shaded "Estimated" on the chart, and growth is never worked out from them. Each account goes back only as far as its bank's transactions do.

**Other banks.** Fidelity, Bank of America and Amex are built in. For any other institution, download its CSV, or its OFX/QFX ("Quicken" or "Money") file if it offers one, and import it the same way. The first time, the page shows **Teach this file**: the file's first rows, with first guesses at which columns hold the date, the amount and the description, and whether spending shows as negative or positive. Check them against the preview of how the rows will be stored, pick the account (or describe a new one: for a card, which account pays it, and for a retirement account, which yearly limit it counts toward), and click **Save and import**. From then on, files with that layout import by themselves. If you have more than one account they could be for, such as two cards at one bank, or the columns are also the ones Amex or Bank of America uses, the page asks which one each time. A form waits until you answer it, also when you import other files meanwhile; **Leave this file out** closes it and leaves the saved file as it is. If its dates don't show whether the month or the day comes first, the page asks that too, once. An OFX file only asks which of your accounts it belongs to. From a brokerage's OFX file only cash movements, positions and cash are read, not trades or dividends. Stay with one format for an account, CSV or OFX: they word the same transaction differently, so the weeks that are in both count twice. What you teach is saved in `data/formats.toml` (`formats.example.toml` shows its shape). A Fidelity file asks the same way about any account in it that isn't one of yours yet, such as the first time you import one after teaching another bank: what each is (brokerage, a 401(k), a Roth IRA, an HSA, cash), with first guesses from its name. It's added to `data/accounts.toml` by the name in Fidelity's Account column, so you never type that in by hand. A positions download that skipped an account offers **Add them**, which opens the same form at the top of the page; uploading that file again opens it too. A Bank of America or Amex file whose account isn't one of yours yet (after teaching another bank first, say) asks to add it: it's the example's BofA checking or Amex, under the same key, so anything imported to it before counts again, with the example's transfers to accounts of yours, and for Amex without BofA, which of your accounts pays it.

Moves between your own accounts (a card payment, cash to brokerage, a wire) are matched up and never count as spending. They match by the transfer pairs in `data/accounts.toml`, or when equal amounts leave one account and reach another within days and both sides say wire, transfer or EFT. When only one side has been imported, it counts as a transfer if it holds its pair's hint, until the other account has rows more than 10 days later, or its own account more than 45 days later. So keep importing every account you list: while a card has no later rows, its newest payments are in no month's spending, and neither is what they paid for. Any other deposit nothing explains is in neither spending nor income until you sort it, and money out that isn't matched counts as spending.

**Between your accounts**, on This month above Uncategorized, lists what is still open: unsorted deposits, rows that wait for their other side, and money out that may be a move. Each row has three choices, saved at once for that row alone. **Between my accounts** counts it as a move, and links it to its other side, also when that says only "Withdrawal". **From outside** makes a deposit income, and leaves money out as spending. **Choose a category** gives it one; tick **Always for this text** to save a rule for later rows too (refused while other rows with that text count as moves, since it could take them apart). The closed line below lists the pairs matched by amount, each with **Not a match**, and what you chose, each with **Undo**. A rule is not among them: take its line out of `rules.csv` and click **Re-run rules**.

If the same move keeps showing up there, the transfer pairs need a line for it, or a rule with the category `transfer`: tick **Always for this text**, then choose Transfer. Rows it matches later count as moves at once. One without its other side is still listed as waiting, until its own account has rows more than 45 days later or you click Between my accounts. Such a rule also files a wire from somebody else as a transfer; to prevent that, fill in its `account`, `min` and `max` in `rules.csv`. A card paid from an account that has no pair with it needs one of the two as well, or the payment counts on top of the card's purchases.

## What's in the data folder

| File | Holds |
| --- | --- |
| `finance.db` | Every transaction imported, with its category, and every balance recorded |
| `exports/` | Every file you've imported, kept |
| `accounts.toml` | Your accounts, the transfers between them, your pay schedule |
| `budget.toml` | Your budget, written by the interview or the page's Edit switches |
| `rules.csv` | Your category rules |
| `categories.toml` | Categories and subcategories of your own, added on the page, and how Amex's categories map to yours |
| `splits.csv` | Rows you itemized on the page: each one's lines, category and amount |
| `moves.csv` | What you chose for single rows under **Between your accounts** |
| `item_rules.csv` | Your rules for the items on receipts, matched against the product name |
| `receipts.csv` | Receipts you typed in: each one's items, tax, shipping and discount, and the name of its attachment |
| `receipts/` | Receipts (PDFs, photos) you attached to a row, kept and opened from the page, never read |
| `desk.url`, `desk.token` | Only if you send positions to analyst-desk: its address and token |
| `fund_prices.json` | FXAIX's daily prices, for the **All in S&P 500** line; made again when it's gone |
| `desk_outbox.json` | The positions message that waits until analyst-desk accepts it (holdings, no account numbers) |
| `feeds.toml` | Only with bank feeds: the services' keys and which account there is which of yours. Never share it |
| `feeds_status.json` | When each bank feed last worked, and what is wrong with it |
| `inbox/` | Exports waiting to import, and `held/` for any the page couldn't import by itself |
| `formats.toml` | The layouts of other banks' files, and which account an OFX file belongs to |
| `phone.json` | Left over from phone access, which was removed on 18 Dec 2026. `phone_cleanup.py` reads it to take phone access down, so delete it only after that has run (see **Phone access was removed** above) |
| `server.url` | The page's address on your server, once you've moved it there: Personal Finance on the Desktop opens that instead |

None of it is tracked by git. Back the folder up some other way, such as Time Machine.

## Tests

```bash
uv run pytest
```

All of them run on made-up rows, in an empty temporary data folder: `tests/conftest.py` sets `FINANCE_DATA_DIR` to it, whatever it said before, and unsets `FINANCE_INBOX_DIR`. `uv run export_public.py --check` checks that no shared file carries personal data; CI runs both on every push. Your account names and amounts, and your server's address (`server.url`), come from the data folder of the main checkout (also when you run the check in a git worktree) and from the folder `FINANCE_DATA_DIR` names, if that is another one. With no `accounts.toml` or `budget.toml` in either, as in CI, the check still passes and says which of the two it did not look for. A missing `server.url` is only mentioned.

Comments in the code point to `docs/spec.md`, the specification. It is private, so the public copy doesn't have it; this README says how everything is used.

## License

MIT; see [LICENSE](LICENSE).

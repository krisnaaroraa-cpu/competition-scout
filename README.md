# Competition Scout Agent

An agent that answers one question properly: of every competition open to a person right now, which are worth their build time, and what does each one actually pay.

## Where this project has been entered

This project was built before Hack Uttar Pradesh 2026, and it is entered in more than one place. Nothing here is hidden:

- **Hack Uttar Pradesh 2026** (Riwa Creatives, Unstop) — the submission this README belongs to.
- **Cognizant Open Agentic Web Challenge** — closes 11 January 2027.
- **Code for Humanity** (Devpost) — closes 15 January 2027.

The same code, the same public demo, the same author. Each entry states where else the work is entered.

## Why it exists

Listing sites advertise total prize value. A hackathon headline of "$30,901 in cash" turned out, on its own prize page, to be **$93 cash** plus sponsor credits and memberships valued with a team of four assumed. A person who trusts the headline spends a week building for ninety-three dollars. The agent reads the prize page and reports the cash that is actually payable.

## What the agent does

1. Turns a craft list into search queries per source (Devpost, Unstop, itch.io jams, CGTrader challenges).
2. Reads each listing: headline value, closing date, eligibility language.
3. When the headline and the prize page disagree, or the cash portion is unstated, it fetches the rules and prize pages and keeps only figures the text calls cash, ignoring "total value", credits, memberships and subscriptions.
4. Applies verdict rules: closed, fee mentioned, cash payable zero, student status required, cash too small for the build time.
5. Writes a brief ordered by closing date, with every closing time in the reader's timezone, and remembers what it has already reported so nothing repeats.

## Run it

```bash
pip install -r requirements.txt
python run.py --craft 3d,code --limit 10          # live
python run.py --craft code --fixtures fixtures    # replay saved pages, no network
uvicorn app:app --reload                          # HTTP: POST /scan, GET /brief/{id}
```

## The worked example

`python run.py --craft code --fixtures fixtures` prints ForgeHacks December 2026 as headline 30,901 with **cash payable 93**, verdict `maybe` because the rules require current student status, next to CGTrader First Snow at 1,000 verified cash, verdict `enter`. The agent trace shows the two verification fetches that changed the number.

## Limits, stated honestly

- Source coverage is four sites and their public search pages; a listing that renders only client-side will be missed until a browser fetch is added.
- Eligibility is read from text, not enforced; the agent flags what it finds and says when it found nothing.
- Cash parsing is conservative: an unlabelled prize figure stays "unverified" rather than being assumed.

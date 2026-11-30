# Montreal Plex Finder

A team of analysis agents that reads Montreal real estate listings and scores them as investments, and a one-page website that ranks them.

## The agents

| Agent | What it does |
|---|---|
| Listing reader | Reads listing fields or text pasted from Centris (French or English): price, gross revenue, taxes, unit sizes (4 x 5½). Looks up the building in the city's roll. |
| Revenue analyst | Current rents, next year at the TAL guideline, rents at market for vacant units and on turnover. |
| Cost analyst | Mortgage (semi-annual compounding), welcome tax, vacancy, taxes, insurance, maintenance, condo fees. Cap rate, cash flow, cash-on-cash, debt coverage. |
| Risk inspector | Red flags in the description (no legal warranty, pyrite, foundation, oil tank, aluminum wiring, flood zone, estate sale…), building age, more units listed than the city has on record, price vs city valuation. |
| Neighbourhood analyst | Price per unit against the borough's typical value for the same building type. |

Each listing gets a score from 0 to 100, a list of good points, and problems graded by severity.

## Data

All public, from [donnees.montreal.ca](https://donnees.montreal.ca): the assessment roll (every property's units, floors, year built) joined to the 2026 municipal tax bills (city valuation and actual tax). Rules and sources are in `mtlre/rules.py`.

```bash
python -m mtlre.build_data   # downloads ~3 GB, builds data/market.sqlite (not committed)
```

`data/boroughs.json` (borough statistics) is committed, so the site builds without the database; listings then skip the roll lookup.

## Run

```bash
python -m mtlre listings/examples.json   # writes site/index.html
python -m pytest tests
```

`listings/examples.json` holds example listings: real buildings from the roll with made-up prices, rents and descriptions. The page hides their addresses.

## Next

Real listings need a feed: the agency's Centris member feed or CREA DDF, with the broker's written approval. Scraping Centris is against its terms.

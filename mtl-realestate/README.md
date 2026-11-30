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

| Records analyst | Building permits since 1990, the city's lead service line test, distances to metro, supermarket, grocery, daycare, park and Bixi, and the parking rules posted out front. |
| Market analyst | Valuation change 2022→2025 against the borough, value against similar buildings within 400 m, renovation activity nearby, new units in permits within 1 km, a walk access score, and value-add or large-lot flags. |
| Site inspector | Bed bugs, fire calls, salubrity inspections and convictions at the address; flood zone, contaminated land, highway and rail distance, heritage, urban-plan height and density, tree cover, heat island; bus frequency, REM and future Blue line walks; Airbnb density. |
| Condo analyst | Fees per square foot, price per square foot against the borough, condo red flags (special assessments, contingency fund, lawsuits, rental rules), and the cost of living in it against renting. |

Each listing gets a score from 0 to 100, a list of good points, and problems graded by severity.

## The website

- **Listings**: analysed listings with pictures (drawings for examples, your photos for pasted listings), score breakdown, offers, 5-year outlook, records, condo analysis, checklist and notes.
- **Search**: every residential address in the city (239,000), filtered by type, units, year, valuation, walking distance to metro/groceries/daycares/parks/Bixi, lead test, permits and parking rules.
- **Map**: the same data drawn on a canvas with the metro network, layers for each kind of place and the parking signs, coloured by type, age, value, metro distance, lead test or last permit.
- **Deal tools** on each listing: renovation and TAL increases, CMHC MLI Select financing, price and rate table, refinance, similar buildings.
- **Ask Claude** (where the viewer allows it): an investment memo or answers about a listing, optionally with its photos.
- **Team workspace** (shared database): pasted listings, saved listings, notes, checklists and saved searches shared with everyone who can edit the page.
- **Add a Centris listing**: paste the page text; the address is looked up in the city's records in the browser.

## Data

All public:
- [donnees.montreal.ca](https://donnees.montreal.ca): assessment roll, 2026 tax bills, building permits, lead service line screening, food establishments (supermarkets, groceries, daycares), green spaces, street parking signs, borough limits.
- STM GTFS (metro lines and stations) and Bixi GBFS (stations).
- Géobase (city street network): every address is placed on its street from the civic ranges, and walking distances follow the streets (`mtlre/walk.py`).
- CMHC Rental Market Survey (October 2025): rents, new-tenant rents and vacancy for the 18 island zones (`data/rents.json`).
- City of Montreal: bed bug exterminations, fire calls, salubrity inspections and convictions, rail lines, tree canopy, heat islands, heritage inventory, urban plan heights and PUM 2050 density.
- Quebec: flood zones (BDZI), contaminated land registry (GTC), protected heritage sites. OpenStreetMap (REM stations), Inside Airbnb.
- Tax history 2021-2026: valuation growth compares 2022 and 2025, the last fully phased-in years of the 2020 and 2023 rolls.

Rules and sources are in `mtlre/rules.py`. Lead result codes follow the city's own lead map.

```bash
python -m mtlre.build_data   # downloads ~3.3 GB of open data; builds data/market.sqlite and site/addr, site/search, site/map (not committed)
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

# Grocery List Generator

Picks random recipes from `api/recipes.json` and builds a produce shopping list
with an estimated cost, using the Park Slope Food Coop produce price list.

## Setup

Install [uv](https://docs.astral.sh/uv/), then from the project root:

    uv sync

This creates `.venv` with the locked dependencies, downloading Python 3.14 if needed.

## Web app

    uv run api/web.py

Open <http://127.0.0.1:8000> to choose dinners, get the produce list, add recipes
and update prices. Set `PORT` to use another port. The chosen dinners are part of
the address, so a plan can be bookmarked or shared. Ticked items are remembered
in the browser.

It is server-rendered with FastAPI, plus one small script and no build step. For
hosting, run it from `api/`:

    uv run uvicorn web:app --host 0.0.0.0 --port 8000

Hosted this way it is **read-only**, because there is no login. Only `web.py` run
directly allows editing, and it only accepts connections from your own computer.
Set `GROCERY_BASE_PATH` (such as `/groceries`) if a proxy serves it under a path
and strips that path. `item_dump.json` and `site_dump.txt` aren't in git, so they
need to be supplied to the host.

## Command line

    uv run api/match_produce.py    # refresh prices if needed, write output.json

Each run checks the date printed on the saved price page. If it isn't today's,
the current page is downloaded and used if it is newer. If that fails, you get a
warning and the saved prices are used.

The coop's site may answer scripts with a bot challenge (HTTP 403). If so, open
<https://www.foodcoop.com/produce/> in a browser, save the page as HTML and
import it:

    uv run api/parse_script.py --from-file page.html

Running `parse_script.py` without arguments forces a download.

## Adding recipes

    uv run api/add_recipe.py                          # type or paste one in
    uv run api/add_recipe.py https://example.com/soup # import from a website
    uv run api/add_recipe.py --from-folder            # import new pages saved in recipes/
    uv run api/add_recipe.py --from-file page.html    # import one saved page

You can review each recipe before it is saved, and fix any ingredient wrongly
guessed as produce or pantry. Options: `--name`, `--dessert` / `--no-dessert`,
`--replace` (overwrite a recipe) and `--yes` (skip the review).

Importing works with sites that publish standard (schema.org) recipe data. Some
sites block scripts, and NYT Cooking's terms prohibit automated downloads, so
for those save the page from your browser as HTML in `recipes/` and use
`--from-folder`. Recipes you already have are skipped. Only the name, ingredients
and link are kept, not the instructions. Git ignores the saved pages.

## Output

- `produce_totals`: what to buy, the matched coop item and its cost
- `total_cost`: sum of those costs
- `unpriced`: produce left out of the total, with the reason

Costs are estimates. Weights and volumes are converted with the approximate
factors in `conversion_factors.json`; add one there when an ingredient is
reported as having no usable conversion.

## Tests

    uv run python -m unittest discover -s api

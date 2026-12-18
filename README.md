# Grocery List Generator

Picks random recipes from `api/recipes.json` and builds a produce shopping list
with an estimated cost, using the Park Slope Food Coop produce price list.

## Setup

Install [uv](https://docs.astral.sh/uv/), then from the project root:

    uv sync

This creates `.venv` with the locked dependencies, downloading Python 3.14 if needed.

## Usage

    uv run api/match_produce.py    # refresh prices if needed, write output.json

Each run checks the date printed on the saved price page. If it isn't today's,
the current page is downloaded and used if it is newer. If that fails, you get a
warning and the saved prices are used.

The coop's site may answer scripts with a bot challenge (HTTP 403). If so, open
<https://www.foodcoop.com/produce/> in a browser, save the page as HTML and
import it:

    uv run api/parse_script.py --from-file page.html

Running `parse_script.py` without arguments forces a download.

## Output

- `produce_totals`: what to buy, the matched coop item and its cost
- `total_cost`: sum of those costs
- `unpriced`: produce left out of the total, with the reason

Costs are estimates. Weights and volumes are converted with the approximate
factors in `conversion_factors.json`; add one there when an ingredient is
reported as having no usable conversion.

## Tests

    uv run python -m unittest discover -s api

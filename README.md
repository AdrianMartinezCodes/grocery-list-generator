# Grocery List Generator

Picks random recipes from `api/recipes.json` and builds a produce shopping list
with an estimated cost, using the Park Slope Food Coop produce price list.

## Setup

    cd api
    python3 -m venv venv
    venv/bin/pip install -r requirements.txt

## Usage

    venv/bin/python parse_script.py                        # download current prices
    venv/bin/python parse_script.py --from-file page.html  # or import a saved page
    venv/bin/python match_produce.py                       # write output.json

The coop's site may answer scripts with a bot challenge (HTTP 403). If so, open
<https://www.foodcoop.com/produce/> in a browser, save the page as HTML and use
`--from-file`. A failed download or import leaves the existing prices untouched.

## Output

- `produce_totals`: what to buy, the matched coop item and its cost
- `total_cost`: sum of those costs
- `unpriced`: produce left out of the total, with the reason

Costs are estimates. Weights and volumes are converted with the approximate
factors in `conversion_factors.json`; add one there when an ingredient is
reported as having no usable conversion.

## Tests

    cd api && venv/bin/python -m unittest

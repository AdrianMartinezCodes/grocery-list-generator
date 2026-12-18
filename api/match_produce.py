import json
import re
import sys
import unicodedata
from fractions import Fraction
from functools import lru_cache
from pathlib import Path

from rapidfuzz import fuzz
import inflect

from parse_script import refresh_if_stale
from pick_recipes import pick_random_recipes

API_DIR = Path(__file__).resolve().parent
TOKEN_MATCH_THRESHOLD = 85

UNIT_ALIASES = {
    'whole': 'each',
    'lb': 'pound',
    'lbs': 'pound',
    'oz': 'ounce',
    'g': 'gram',
    'kg': 'kilogram',
    'tablespoon': 'tbsp',
    'teaspoon': 'tsp',
}

# Conversions that hold for any ingredient
WEIGHT_IN_POUNDS = {'pound': 1, 'ounce': 1 / 16, 'gram': 1 / 453.592, 'kilogram': 2.20462}

# Recipe names that differ from the store's
INGREDIENT_ALIASES = {
    ('green', 'onion'): ('scallion',),
    ('spring', 'onion'): ('scallion',),
    ('bell', 'pepper'): ('pepper',),
    ('yukon', 'gold', 'potato'): ('gold', 'potato'),
}
# Store headings that recipes usually leave out, as in "Herbs - thyme"
CATEGORY_WORDS = {'herb', 'pepper', 'squash'}

# Store items sold "each" that are really a package of several
PACKAGE_PATTERN = re.compile(r'\b(bags?|bunch|tote|cups?|box|pack)\b|\d\s*(#|lbs?\b|oz\b)', re.IGNORECASE)
# Specialty or prepared forms, only chosen if the recipe asks or nothing plainer fits
SPECIALTY_WORDS = {'baby', 'black', 'blossom', 'cherry', 'diced', 'grape', 'mini', 'pearl'}

# Whole numbers, decimals, fractions ("1/4") and mixed numbers ("1 1/2")
QUANTITY_PATTERN = re.compile(r'(?:(\d{1,6})\s+)?(\d{1,6}/\d{1,6})|\d{1,6}(?:\.\d{1,6})?|\.\d{1,6}')

p = inflect.engine()


@lru_cache(maxsize=None)
def singularize(word):
    # "asparagus" is already singular
    return word if word.endswith('us') else p.singular_noun(word) or word


@lru_cache(maxsize=None)
def tokenize(text):
    # Drop accents so that "jalapeño" equals "jalapeno"
    text = unicodedata.normalize('NFKD', text.lower()).encode('ascii', 'ignore').decode()
    return tuple(singularize(word) for word in re.findall(r'[a-z]+', text))


def ingredient_tokens(name):
    """Tokenize a recipe ingredient using the store's terms."""
    tokens = tokenize(name)
    for phrase, replacement in INGREDIENT_ALIASES.items():
        if tokens[-len(phrase):] == phrase:
            return tokens[:-len(phrase)] + replacement
    return tokens


def normalize_name(name):
    return ' '.join(tokenize(name))


def normalize_unit(unit):
    """Reduce spellings such as 'per pound', 'pounds' and 'lb' to one form."""
    unit = unit.lower().strip().removeprefix('per ').strip()
    unit = UNIT_ALIASES.get(unit, unit)
    unit = singularize(unit) if unit else 'each'
    return UNIT_ALIASES.get(unit, unit)


def load_conversions(path=API_DIR / 'conversion_factors.json'):
    """Return {ingredient: {(from_unit, to_unit): factor}}, including inverses."""
    raw = json.loads(Path(path).read_text(encoding='utf-8'))['conversions']
    conversions = {}
    for name, factors in raw.items():
        table = conversions.setdefault(normalize_name(name), {})
        for key, factor in factors.items():
            source, target = (normalize_unit(unit) for unit in key.split('_to_'))
            table[source, target] = factor
            table.setdefault((target, source), 1 / factor)
    return conversions


conversion_factors = load_conversions()


def parse_quantity(quantity):
    """Parse a recipe quantity, returning None if it isn't a positive number."""
    match = QUANTITY_PATTERN.fullmatch(str(quantity).strip())
    if not match:
        return None
    whole, fraction = match.groups()
    try:
        value = int(whole or 0) + Fraction(fraction) if fraction else Fraction(match.group())
    except ZeroDivisionError:
        return None
    return float(value) if value > 0 else None


def convert_unit(ingredient_name, quantity, recipe_unit, store_unit):
    """Convert a quantity to the store's unit, or return None if there is no known factor."""
    source, target = normalize_unit(recipe_unit), normalize_unit(store_unit)
    if source == target:
        return quantity
    if source in WEIGHT_IN_POUNDS and target in WEIGHT_IN_POUNDS:
        return quantity * WEIGHT_IN_POUNDS[source] / WEIGHT_IN_POUNDS[target]
    # Try the full name first, then more general ones: "yellow onion", then "onion"
    tokens = ingredient_tokens(ingredient_name)
    for start in range(len(tokens)):
        table = conversion_factors.get(' '.join(tokens[start:]), {})
        if (source, target) in table:
            return quantity * table[source, target]
        for unit, pounds in WEIGHT_IN_POUNDS.items():
            if source in WEIGHT_IN_POUNDS and (unit, target) in table:
                return quantity * WEIGHT_IN_POUNDS[source] / pounds * table[unit, target]
    return None


def parse_price(price):
    return float(price.replace('$', ''))


def description(item):
    # Items without a brand repeat the name in the brand field
    return item['name'] if item['brand'] == item['name'] else f"{item['name']} {item['brand']}"


def tokens_match(a, b):
    # Short words are too alike to compare loosely: "pea" and "pear"
    return a == b or (min(len(a), len(b)) >= 5 and fuzz.ratio(a, b) >= TOKEN_MATCH_THRESHOLD)


def find_matches(name, produce_list):
    """Return items that contain every word of the ingredient name.

    The item's own leading word must be one of them, so "squash" can match
    "Squash - acorn" but not an item that only mentions squash in its details.
    If nothing matches that way, items under a general heading are accepted, so
    "thyme" can match "Herbs - thyme".
    """
    wanted = ingredient_tokens(name)
    matches = []
    category_matches = []
    for item in produce_list:
        item_tokens = tokenize(description(item))
        if not wanted or not item_tokens:
            continue
        if not all(any(tokens_match(word, token) for token in item_tokens) for word in wanted):
            continue
        if any(tokens_match(item_tokens[0], word) for word in wanted):
            matches.append(item)
        elif item_tokens[0] in CATEGORY_WORDS:
            category_matches.append(item)
    return matches or category_matches


def choose_item(name, quantity, recipe_unit, matches):
    """Return (item, quantity in the item's unit) for the plainest, then cheapest, usable match."""
    wanted = set(ingredient_tokens(name))
    options = []
    for item in matches:
        # One carrot is not one bag of carrots, and herbs are always sold by the package
        packaged = PACKAGE_PATTERN.search(description(item)) or tokenize(item['name'])[:1] == ('herb',)
        if normalize_unit(recipe_unit) == normalize_unit(item['unit']) == 'each' and packaged:
            continue
        converted = convert_unit(name, quantity, recipe_unit, item['unit'])
        if converted is None:
            continue
        specialty = len((SPECIALTY_WORDS & set(tokenize(description(item)))) - wanted)
        options.append((specialty, converted * parse_price(item['price']), item, converted))
    if not options:
        return None
    _, _, item, converted = min(options, key=lambda option: option[:2])
    return item, converted


def calculate_grocery_list(recipes, produce_list, include_desserts=True):
    """Match, convert and total the produce needed for the given recipes."""
    produce_totals = {}
    unpriced = []
    total_cost = 0.0
    selected_recipes = []

    for recipe_name, recipe in recipes.items():
        if not include_desserts and recipe.get('Dessert', False):
            continue
        selected_recipes.append(recipe_name)

        for ingredient in recipe['ingredients']:
            if ingredient['category'] != 'produce':
                continue
            name, unit = ingredient['name'], ingredient['unit']

            choice = None
            quantity = parse_quantity(ingredient['quantity'])
            if quantity is None:
                reason = 'no quantity given' if ingredient['quantity'] is None else 'invalid quantity'
            else:
                matches = find_matches(name, produce_list)
                choice = choose_item(name, quantity, unit, matches)
                reason = 'no usable unit conversion' if matches else 'not in the produce list'
            if choice is None:
                unpriced.append({
                    'recipe': recipe_name,
                    'name': name,
                    'quantity': ingredient['quantity'],
                    'unit': unit,
                    'reason': reason,
                })
                continue

            item, converted = choice
            cost = converted * parse_price(item['price'])
            total_cost += cost

            key = normalize_name(name)
            if key in produce_totals and produce_totals[key]['item'] != description(item):
                # Different recipe units can lead to different store items
                key = f'{key} ({description(item)})'
            entry = produce_totals.setdefault(key, {
                'item': description(item),
                'total_quantity': 0.0,
                'unit': item['unit'],
                'original_price_per_unit': item['price'],
                'cost': 0.0,
            })
            entry['total_quantity'] += converted
            entry['cost'] += cost

    for entry in produce_totals.values():
        entry['total_quantity'] = round(entry['total_quantity'], 3)
        entry['cost'] = round(entry['cost'], 2)

    return {
        'produce_totals': produce_totals,
        'total_cost': round(total_cost, 2),
        'unpriced': unpriced,
        'recipes': selected_recipes,
    }


def match_produce(num_recipes=2):
    produce_list = json.loads((API_DIR / 'item_dump.json').read_text(encoding='utf-8'))
    recipes = json.loads((API_DIR / 'recipes.json').read_text(encoding='utf-8'))
    selected = pick_random_recipes(recipes, num_recipes, include_desserts=False)
    return calculate_grocery_list(selected, produce_list, include_desserts=False)


if __name__ == '__main__':
    try:
        print(refresh_if_stale(), file=sys.stderr)
    except RuntimeError as err:
        sys.exit(str(err))
    result = match_produce()
    (API_DIR / 'output.json').write_text(json.dumps(result, indent=2), encoding='utf-8')
    print(f"Recipes: {', '.join(result['recipes'])}")
    print(f"Estimated produce cost: ${result['total_cost']:.2f}")
    for missing in result['unpriced']:
        print(f"Not priced: {missing['name']} ({missing['reason']})")

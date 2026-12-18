"""Add a recipe to recipes.json from a website, a saved page, or typed ingredients."""
import argparse
import json
import re
import sys
from fractions import Fraction
from html import unescape
from pathlib import Path
from urllib.parse import urlsplit

import requests
from bs4 import BeautifulSoup

import match_produce as mp
from parse_script import ITEM_DUMP, replace_file

RECIPES_FILE = mp.API_DIR / 'recipes.json'
RECIPES_FOLDER = mp.API_DIR.parent / 'recipes'
REQUEST_TIMEOUT = 20  # seconds
MAX_PAGE_BYTES = 10 * 1024 * 1024
# Sites whose terms prohibit automated downloads
NO_DOWNLOAD_SITES = ('nytimes.com',)
SAVE_HINT = ('Open the recipe in your browser, save the page as HTML in the recipes folder and run:\n'
             '  uv run api/add_recipe.py --from-folder')

UNITS = {
    'cup': 'cup', 'tablespoon': 'tbsp', 'tbsp': 'tbsp', 'teaspoon': 'tsp', 'tsp': 'tsp',
    'pound': 'pound', 'lb': 'pound', 'ounce': 'ounce', 'oz': 'ounce',
    'gram': 'gram', 'g': 'gram', 'kilogram': 'kilogram', 'kg': 'kilogram',
    'milliliter': 'ml', 'ml': 'ml', 'liter': 'liter', 'litre': 'liter', 'l': 'liter',
    'pint': 'pint', 'quart': 'quart', 'clove': 'clove', 'head': 'head', 'bunch': 'bunch',
    'bulb': 'bulb', 'spear': 'spear', 'sprig': 'sprig', 'stalk': 'stalk', 'stick': 'stick', 'slice': 'slice', 'piece': 'piece',
    'can': 'can', 'tin': 'can', 'jar': 'jar', 'package': 'package', 'pack': 'package',
    'bag': 'package', 'box': 'package', 'pinch': 'pinch', 'dash': 'dash', 'handful': 'handful',
}
# "3 garlic cloves" means 3 cloves of garlic
TRAILING_UNITS = {'bulb', 'clove', 'head', 'bunch', 'spear', 'sprig', 'stalk'}
PACKAGED_UNITS = {'can', 'jar', 'package'}
DESCRIPTORS = {
    'fresh', 'freshly', 'small', 'medium', 'large', 'big', 'ripe', 'organic', 'whole', 'peeled',
    'chopped', 'diced', 'minced', 'sliced', 'grated', 'finely', 'coarsely', 'roughly', 'thinly',
    'heaping', 'scant', 'packed', 'about', 'trimmed', 'shredded', 'crumbled', 'torn', 'halved',
}
# Words showing that an ingredient comes from the pantry even if it names a vegetable
PROCESSED_WORDS = {
    'powder', 'flake', 'dried', 'ground', 'canned', 'frozen', 'juice', 'sauce', 'paste', 'oil',
    'vinegar', 'broth', 'stock', 'seed', 'extract', 'pickled', 'jarred', 'crushed', 'puree',
    'peppercorn', 'cayenne', 'chip', 'jam', 'syrup',
}

FRACTION_CHARS = {
    '½': '1/2', '⅓': '1/3', '⅔': '2/3', '¼': '1/4', '¾': '3/4', '⅕': '1/5', '⅖': '2/5',
    '⅗': '3/5', '⅘': '4/5', '⅙': '1/6', '⅚': '5/6', '⅛': '1/8', '⅜': '3/8', '⅝': '5/8', '⅞': '7/8',
}
NUMBER = r'(?:\d{1,6}\s+\d{1,4}/\d{1,4}|\d{1,6}/\d{1,4}|\d{0,6}\.\d+|\d{1,6})'
QUANTITY = re.compile(rf'({NUMBER})(?:\s*(?:-|to|or)\s*({NUMBER}))?(?=\D|$)\s*')


class RecipeError(Exception):
    """A problem to show the user without a traceback."""


def clean(text):
    """Collapse whitespace and drop control characters, which could affect the terminal."""
    text = ' '.join(unescape(str(text)).split())
    return ''.join(ch for ch in text if ch.isprintable())


def to_number(text):
    """Convert "2", "0.333333" or "1 1/2" to an int or rounded float."""
    try:
        value = float(sum(Fraction(part) for part in text.split()))
    except ZeroDivisionError:
        return None
    return int(value) if value.is_integer() else round(value, 3)


def word_stem(word):
    return mp.singularize(word.lower().strip('.,'))


def unit_for(word):
    word = word.lower().strip('.,')
    return UNITS.get(word) or UNITS.get(word.rstrip('s')) or UNITS.get(word_stem(word))


def strip_descriptors(words):
    while len(words) > 1 and words[0].lower().strip('.,') in DESCRIPTORS | {'of', 'a', 'an'}:
        words = words[1:]
    return words


def parse_ingredient(line):
    """Split a line such as "2 ½ cups yellow onion, diced" into name, quantity and unit."""
    original = clean(line)
    text = original.replace('–', '-').replace('—', '-').replace('⁄', '/')
    for char, fraction in FRACTION_CHARS.items():
        text = text.replace(char, f' {fraction}')
    text = re.sub(r'^[\s*•▢-]+', '', re.sub(r'\([^()]*\)', ' ', text))
    text = ' '.join(text.split())

    quantity = None
    match = QUANTITY.match(text)
    if match:
        # Buy enough for the top of a range like "2 to 3"
        quantity = to_number(match.group(2) or match.group(1))
        text = text[match.end():]
        # Package sizes: the "15-ounce" of "1 15-ounce can"
        text = re.sub(rf'^-?\s*{NUMBER}[-\s]?(?:ounce|oz|pound|lb|gram|g|ml)s?\b\.?\s*', '', text, flags=re.I)

    # Preparation and serving notes
    text = re.split(r',|;|\s+(?:plus|for|to taste|such as)\b', text, maxsplit=1)[0]
    words = strip_descriptors(text.split())

    unit = None
    if quantity is not None and len(words) > 1:
        # Drop alternative measures such as "pounds/1 kilogram"
        unit = unit_for(words[0].split('/')[0])
        if unit:
            has_alternative = '/' in words[0]
            words = words[1:]
            if has_alternative and len(words) > 1 and unit_for(words[0]):
                words = words[1:]
            words = strip_descriptors(words)
    if unit is None and len(words) > 1 and word_stem(words[-1]) in TRAILING_UNITS:
        unit = word_stem(words[-1])
        words = words[:-1]

    name = ' '.join(words).strip(' .,:') or original
    # "yellow or white onion" becomes "yellow onion"
    name = re.sub(r'^([\w-]+(?: [\w-]+)?) or [\w-]+ ([\w-]+)$', r'\1 \2', name)
    return {'name': name, 'quantity': quantity, 'unit': unit or 'each', 'notes': original}


def is_produce(ingredient, produce_list):
    """Guess whether an ingredient is sold as fresh produce."""
    words = mp.tokenize(ingredient['name'])
    if not words or ingredient['unit'] in PACKAGED_UNITS or PROCESSED_WORDS & set(words):
        return False
    if 'salt' in words or words[-2:] in {('black', 'pepper'), ('white', 'pepper')} or words == ('pepper',):
        return False
    # The last word is the food itself: "yellow or white onion" is an onion
    leads = {tokens[0] for item in produce_list if (tokens := mp.tokenize(mp.description(item)))}
    return (any(mp.tokens_match(words[-1], lead) for lead in leads)
            or bool(mp.find_matches(ingredient['name'], produce_list)))


def build_ingredients(lines, produce_list):
    ingredients = []
    for line in lines:
        if not clean(line):
            continue
        ingredient = parse_ingredient(line)
        # "basil leaves" are sold as basil
        bare = re.sub(r'\s+leaves$', '', ingredient['name'], flags=re.I)
        if bare != ingredient['name'] and is_produce({**ingredient, 'name': bare}, produce_list):
            ingredient['name'] = bare
        ingredient['category'] = 'produce' if is_produce(ingredient, produce_list) else 'pantry'
        ingredients.append(ingredient)
    if not ingredients:
        raise RecipeError('The recipe has no ingredients.')
    return ingredients


def find_recipe_data(data):
    """Find the schema.org Recipe in decoded JSON-LD, which may be nested."""
    pending = [data]
    while pending:
        node = pending.pop()
        if isinstance(node, list):
            pending.extend(node)
        elif isinstance(node, dict):
            types = node.get('@type')
            if 'Recipe' in (types if isinstance(types, list) else [types]) and node.get('recipeIngredient'):
                return node
            pending.extend(value for value in node.values() if isinstance(value, (dict, list)))
    return None


def page_address(soup):
    """Return the web address a page gives for itself, if any."""
    link = soup.find('link', rel='canonical', href=re.compile(r'^https?://'))
    return clean(link['href']) if link else None


def extract_recipe(html):
    """Return (name, ingredient lines, is_dessert, web address) from a recipe page."""
    soup = BeautifulSoup(html, 'html.parser')
    for script in soup.find_all('script', type='application/ld+json'):
        try:
            recipe = find_recipe_data(json.loads(script.string or '', strict=False))
        except (ValueError, RecursionError):
            continue
        if recipe:
            lines = recipe['recipeIngredient']
            lines = [lines] if isinstance(lines, str) else [line for line in lines if isinstance(line, str)]
            labels = f"{recipe.get('recipeCategory', '')} {recipe.get('keywords', '')}".lower()
            return clean(recipe.get('name', '')), lines, 'dessert' in labels, page_address(soup)
    raise RecipeError('No recipe data found in that page. You can type the recipe in instead: '
                      'uv run api/add_recipe.py')


def download_page(url):
    try:
        parts = urlsplit(url)
        host = (parts.hostname or '').lower()
    except ValueError:
        raise RecipeError(f'Not a valid web address: {url}') from None
    if parts.scheme not in ('http', 'https') or not host:
        raise RecipeError('The address must start with http:// or https://')
    if any(host == site or host.endswith(f'.{site}') for site in NO_DOWNLOAD_SITES):
        raise RecipeError(f"{host} doesn't allow automated downloads. {SAVE_HINT}")
    try:
        with requests.get(url, timeout=REQUEST_TIMEOUT, stream=True) as response:
            response.raise_for_status()
            page = bytearray()
            for chunk in response.iter_content(64 * 1024):
                page += chunk
                if len(page) > MAX_PAGE_BYTES:
                    raise RecipeError('That page is too large to be a recipe.')
    except requests.RequestException as err:
        raise RecipeError(f'Could not download the page: {err}\n{SAVE_HINT}') from err
    return bytes(page)


def prompt_recipe():
    """Ask for a recipe name and ingredient lines."""
    name = input('Recipe name: ')
    print('Ingredients, one per line (e.g. "2 cups basil"). Leave a line blank to finish:')
    lines = []
    while line := input('> ').strip():
        lines.append(line)
    return name, lines


def show(name, recipe):
    print(f"\n{name}{' (dessert)' if recipe['Dessert'] else ''}")
    for number, item in enumerate(recipe['ingredients'], 1):
        amount = '' if item['quantity'] is None else f"{item['quantity']} {item['unit']}"
        print(f"{number:>3}. {item['category']:<8} {amount:<14} {item['name']}")


def review(name, recipe):
    """Let the user fix produce/pantry guesses. Returns False if they cancel."""
    while True:
        show(name, recipe)
        answer = input('\nSave? [y]es, [n]o, or line numbers to switch between produce and pantry: ')
        answer = answer.strip().lower()
        if answer in ('y', 'yes'):
            return True
        if answer in ('n', 'no'):
            return False
        for number in re.findall(r'\d+', answer):
            if 1 <= int(number) <= len(recipe['ingredients']):
                item = recipe['ingredients'][int(number) - 1]
                item['category'] = 'pantry' if item['category'] == 'produce' else 'produce'


def load_recipes():
    return json.loads(RECIPES_FILE.read_text(encoding='utf-8')) if RECIPES_FILE.exists() else {}


def find_existing(name, recipes):
    return next((key for key in recipes if key.lower() == name.lower()), None)


def save_recipe(name, recipe):
    recipes = load_recipes()
    if existing := find_existing(name, recipes):
        del recipes[existing]
    recipes[name] = recipe
    replace_file(RECIPES_FILE, json.dumps(recipes, indent=2, ensure_ascii=False) + '\n')


def add(name, lines, dessert, source, produce_list, args):
    """Review and save one recipe. Returns False if the user declines it."""
    name = clean(args.name or name)
    if not name:
        raise RecipeError('The recipe needs a name. Set one with --name.')
    existing = find_existing(name, load_recipes())
    if existing and not args.replace:
        raise RecipeError(f'"{existing}" already exists. Use --replace to overwrite it, or --name to rename this one.')

    recipe = {
        'ingredients': build_ingredients(lines, produce_list),
        'Dessert': dessert if args.dessert is None else args.dessert,
    }
    if source:
        recipe['source'] = source
    if args.yes:
        show(name, recipe)
    elif not review(name, recipe):
        return False
    save_recipe(name, recipe)
    print(f'Saved "{name}".')
    return True


def add_folder(folder, produce_list, args):
    """Add every new recipe page in a folder. Returns the number that failed."""
    if not folder.is_dir():
        raise RecipeError(f'No such folder: {folder}')
    pages = sorted(path for path in folder.iterdir() if path.suffix.lower() in ('.html', '.htm'))
    if not pages:
        raise RecipeError(f'No .html or .htm files in {folder}')
    failed = 0
    for path in pages:
        try:
            name, lines, dessert, source = extract_recipe(path.read_bytes())
            if not args.replace and find_existing(name, load_recipes()):
                print(f'Skipped "{name}": already added.')
            elif not add(name, lines, dessert, source, produce_list, args):
                print(f'Skipped "{name}".')
        except (RecipeError, OSError) as err:
            failed += 1
            print(f'{path.name}: {err}', file=sys.stderr)
    return failed


def main():
    parser = argparse.ArgumentParser(description='Add a recipe. With no arguments, type one in.')
    origin = parser.add_mutually_exclusive_group()
    origin.add_argument('url', nargs='?', help='recipe page to import')
    origin.add_argument('--from-file', type=Path, metavar='HTML', help='import a recipe page saved from a browser')
    origin.add_argument('--from-folder', type=Path, nargs='?', const=RECIPES_FOLDER, metavar='DIR',
                        help='import every new saved page in a folder (default: recipes/)')
    parser.add_argument('--name', help='name to save the recipe under')
    parser.add_argument('--dessert', action=argparse.BooleanOptionalAction, help='mark as a dessert or not')
    parser.add_argument('--replace', action='store_true', help='overwrite a recipe with the same name')
    parser.add_argument('--yes', action='store_true', help='save without reviewing')
    args = parser.parse_args()
    if args.from_folder and args.name:
        parser.error('--name only works with a single recipe')

    try:
        produce_list = json.loads(ITEM_DUMP.read_text(encoding='utf-8')) if ITEM_DUMP.exists() else []
        if not produce_list:
            print('No saved prices, so every ingredient will start as pantry.', file=sys.stderr)

        if args.from_folder:
            if failed := add_folder(args.from_folder, produce_list, args):
                sys.exit(f'{failed} page(s) could not be imported.')
            return
        if args.url or args.from_file:
            page = download_page(args.url) if args.url else args.from_file.read_bytes()
            name, lines, dessert, source = extract_recipe(page)
            source = args.url or source
        else:
            name, lines = prompt_recipe()
            dessert = args.dessert is None and input('Dessert? [y/N] ').strip().lower() in ('y', 'yes')
            source = None
        if not add(name, lines, dessert, source, produce_list, args):
            sys.exit('Not saved.')
    except (RecipeError, OSError) as err:
        sys.exit(str(err))
    except (EOFError, KeyboardInterrupt):
        sys.exit('\nNot saved.')


if __name__ == '__main__':
    main()

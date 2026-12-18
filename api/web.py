"""Web app for planning dinners and building the produce list.

    uv run api/web.py          run locally, with editing enabled
    uvicorn web:app            for hosting: read-only, because there is no login
"""
import hashlib
import json
import os
import threading
from contextlib import asynccontextmanager
from functools import lru_cache
from typing import Annotated
from urllib.parse import urlencode, urlsplit

from fastapi import FastAPI, File, Form, Query, Request, UploadFile
from fastapi.responses import PlainTextResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from starlette.middleware.gzip import GZipMiddleware

import add_recipe
import match_produce as mp
import parse_script
from pick_recipes import pick_random_recipes

# Set when the app is served under a path, such as /groceries
BASE_PATH = os.environ.get('GROCERY_BASE_PATH', '').rstrip('/')
LOCAL_HOSTS = {'localhost', '127.0.0.1'}
MAX_BODY_BYTES = add_recipe.MAX_PAGE_BYTES + 1024 * 1024
MAX_DINNERS = 7
UNIT_LABELS = {'per pound': 'lb', 'per bunch': 'bunch', 'each': 'each'}
SECURITY_HEADERS = {
    'Content-Security-Policy': "default-src 'none'; style-src 'self'; script-src 'self'; connect-src 'self'; "
                               "img-src 'self'; form-action 'self'; base-uri 'none'; frame-ancestors 'none'",
    'X-Content-Type-Options': 'nosniff',
    # Not "no-referrer": that would blank the Origin header checked below
    'Referrer-Policy': 'same-origin',
}

write_lock = threading.Lock()


def refresh_prices():
    with write_lock:
        return parse_script.refresh_if_stale()


def refresh_prices_quietly():
    try:
        print(refresh_prices())
    except (RuntimeError, OSError) as err:
        print(err)


@asynccontextmanager
async def lifespan(app):
    if app.state.editable:
        # In the background, so a slow or blocked download never delays the app
        threading.Thread(target=refresh_prices_quietly, daemon=True).start()
    yield


app = FastAPI(lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)
app.state.editable = False
app.add_middleware(GZipMiddleware, minimum_size=500)
app.mount('/static', StaticFiles(directory=mp.API_DIR / 'static'), name='static')
templates = Jinja2Templates(directory=mp.API_DIR / 'templates')


@app.middleware('http')
async def guard(request: Request, call_next):
    response = reject(request) or await call_next(request)
    response.headers.update(SECURITY_HEADERS)
    if request.url.path.startswith('/static/') and request.query_params.get('v'):
        response.headers['Cache-Control'] = 'public, max-age=31536000, immutable'
    else:
        response.headers.setdefault('Cache-Control', 'no-cache')
    return response


def reject(request):
    """Return an error response for a request that isn't allowed, or None."""
    host = request.headers.get('host', '')
    if app.state.editable and urlsplit(f'//{host}').hostname not in LOCAL_HOSTS:
        # Stops other websites reaching the local app through DNS rebinding
        return PlainTextResponse('Unknown host', 400)
    if request.method in ('GET', 'HEAD'):
        return None
    if not app.state.editable:
        return PlainTextResponse('Editing is turned off on this site.', 403)
    if urlsplit(request.headers.get('origin', '')).netloc != host:
        return PlainTextResponse('Cross-site request blocked', 403)
    length = request.headers.get('content-length', '')
    if not length.isdecimal():
        return PlainTextResponse('Length required', 411)
    if int(length) > MAX_BODY_BYTES:
        return PlainTextResponse('That file is too large.', 413)
    return None


@lru_cache(maxsize=8)
def read_json(path, _modified):
    return json.loads(path.read_text(encoding='utf-8'))


def load(path, default):
    """Read a JSON file, re-reading it only when it changes. Don't modify the result."""
    try:
        return read_json(path, path.stat().st_mtime_ns)
    except FileNotFoundError:
        return default


def load_recipes():
    return load(add_recipe.RECIPES_FILE, {})


def load_produce():
    return load(parse_script.ITEM_DUMP, [])


@lru_cache(maxsize=1)
def read_price_date(_modified):
    return parse_script.saved_price_date()


def price_date():
    try:
        return read_price_date(parse_script.SITE_DUMP.stat().st_mtime_ns)
    except FileNotFoundError:
        return None


@lru_cache(maxsize=None)
def static_url(name):
    digest = hashlib.sha256((mp.API_DIR / 'static' / name).read_bytes()).hexdigest()[:12]
    return f'{BASE_PATH}/static/{name}?v={digest}'


def amount(quantity):
    return f'{quantity:.2f}'.rstrip('0').rstrip('.')


def nice_date(day):
    return f'{day:%B} {day.day}, {day.year}'


templates.env.globals.update(static_url=static_url, base=BASE_PATH)
templates.env.filters.update(amount=amount, nice_date=nice_date, unit=lambda unit: UNIT_LABELS.get(unit, unit))


def page(request, template, status=200, **context):
    context.update(editable=app.state.editable, price_date=price_date())
    return templates.TemplateResponse(request, template, context, status_code=status)


def redirect(path):
    return RedirectResponse(f'{BASE_PATH}{path}', status_code=303)


@app.get('/')
def plan(request: Request, r: Annotated[list[str], Query()] = []):
    recipes = load_recipes()
    chosen = {name: recipes[name] for name in recipes if name in set(r)}
    pantry = [
        {'recipe': name, 'names': [i['name'] for i in recipe['ingredients'] if i['category'] != 'produce']}
        for name, recipe in chosen.items()
    ]
    return page(
        request, 'plan.html', recipes=recipes, chosen=chosen,
        result=mp.calculate_grocery_list(chosen, load_produce()),
        pantry=[entry for entry in pantry if entry['names']],
        max_dinners=min(MAX_DINNERS, sum(not recipe.get('Dessert') for recipe in recipes.values())),
    )


@app.get('/shuffle')
def shuffle(n: int = 3):
    recipes = load_recipes()
    available = sum(not recipe.get('Dessert') for recipe in recipes.values())
    picked = pick_random_recipes(recipes, max(0, min(n, MAX_DINNERS, available)), include_desserts=False)
    response = redirect('/?' + urlencode({'r': list(picked)}, doseq=True))
    response.headers['Cache-Control'] = 'no-store'
    return response


@app.get('/prices')
def prices(request: Request):
    return page(request, 'prices.html', items=load_produce())


@app.post('/prices')
def upload_prices(request: Request, file: Annotated[UploadFile, File()]):
    try:
        html = file.file.read().decode('utf-8')
        with write_lock:
            parse_script.save_page(html)
    except ValueError:  # includes UnicodeDecodeError
        return page(request, 'prices.html', 400, items=load_produce(),
                    message="That file isn't the co-op's price page. Your existing prices were kept.")
    return redirect('/prices')


@app.post('/prices/refresh')
def check_prices(request: Request):
    try:
        message = refresh_prices()
    except RuntimeError as err:
        message = str(err)
    # Later lines are command line instructions
    message = message.splitlines()[0].removeprefix('WARNING: ')
    return page(request, 'prices.html', items=load_produce(), message=message)


@app.get('/recipes')
def recipe_list(request: Request):
    return page(request, 'recipes.html', recipes=load_recipes(), form={})


@app.post('/recipes/review')
def review_recipe(request: Request, url: Annotated[str, Form()] = '', name: Annotated[str, Form()] = '',
                  ingredients: Annotated[str, Form()] = '', file: Annotated[UploadFile | None, File()] = None):
    dessert, source = False, None
    try:
        if file and file.filename:
            name, lines, dessert, source = add_recipe.extract_recipe(file.file.read())
        elif url.strip():
            source = url.strip()
            name, lines, dessert, _ = add_recipe.extract_recipe(add_recipe.download_page(source))
        else:
            lines = ingredients.splitlines()
        parsed = add_recipe.build_ingredients(lines, load_produce())
    except add_recipe.RecipeError as err:
        # Later lines are command line instructions
        message = str(err).splitlines()[0].removesuffix(add_recipe.SAVE_HINT.splitlines()[0]).strip()
        if url.strip():
            message += ' Try saving the page from your browser and uploading the file.'
        return page(request, 'recipes.html', 400, recipes=load_recipes(), message=message,
                    form={'url': url, 'name': name, 'ingredients': ingredients})
    return page(request, 'review.html', name=name, ingredients=parsed, dessert=dessert, source=source or '')


@app.post('/recipes')
def save_recipe(request: Request, name: Annotated[str, Form()] = '', source: Annotated[str, Form()] = '',
                dessert: Annotated[bool, Form()] = False, replace: Annotated[bool, Form()] = False,
                item_name: Annotated[list[str], Form()] = [], item_quantity: Annotated[list[str], Form()] = [],
                item_unit: Annotated[list[str], Form()] = [], item_category: Annotated[list[str], Form()] = [],
                item_notes: Annotated[list[str], Form()] = []):
    name = add_recipe.clean(name)
    ingredients, errors = [], []
    columns = (item_name, item_quantity, item_unit, item_category, item_notes)
    if len({len(column) for column in columns}) != 1:
        return PlainTextResponse('Incomplete form', 400)
    for raw_name, quantity, unit, category, notes in zip(*columns):
        ingredient_name, quantity = add_recipe.clean(raw_name), quantity.strip()
        if not ingredient_name:
            continue  # clearing the name removes the ingredient
        if quantity and mp.parse_quantity(quantity) is None:
            errors.append(f'"{quantity}" isn\'t an amount for {ingredient_name}. Use a number or fraction like 1 1/2.')
        ingredients.append({
            'name': ingredient_name,
            'quantity': quantity if errors else add_recipe.to_number(quantity) if quantity else None,
            'unit': add_recipe.clean(unit) or 'each',
            'notes': add_recipe.clean(notes),
            'category': 'produce' if category == 'produce' else 'pantry',
        })
    if not name:
        errors.append('Give the recipe a name.')
    if not ingredients:
        errors.append('The recipe needs at least one ingredient.')

    recipe = {'ingredients': ingredients, 'Dessert': dessert}
    if urlsplit(source).scheme in ('http', 'https'):
        recipe['source'] = source
    exists = False
    if not errors:
        with write_lock:
            exists = bool(add_recipe.find_existing(name, add_recipe.load_recipes()))
            if not exists or replace:
                add_recipe.save_recipe(name, recipe)
                return redirect('/recipes')
        errors.append(f'You already have a recipe called "{name}". Rename this one, or tick Replace.')
    return page(request, 'review.html', 400, name=name, ingredients=ingredients, dessert=dessert, source=source,
                errors=errors, exists=exists)


@app.get('/health')
def health():
    return {'status': 'ok'}


if __name__ == '__main__':
    import uvicorn

    app.state.editable = True
    uvicorn.run(app, host='127.0.0.1', port=int(os.environ.get('PORT', 8000)))

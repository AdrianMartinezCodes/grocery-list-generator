import argparse
import json
import re
import sys
from datetime import date, datetime
from pathlib import Path

import requests
from bs4 import BeautifulSoup


PRODUCE_URL = 'https://www.foodcoop.com/produce/'
REQUEST_TIMEOUT = 20  # seconds
API_DIR = Path(__file__).resolve().parent
SITE_DUMP = API_DIR / 'site_dump.txt'
ITEM_DUMP = API_DIR / 'item_dump.json'
PRICE_DATE_PATTERN = re.compile(r'Prices for\s+\w+,\s+(\w+ \d{1,2}, \d{4})')
IMPORT_HINT = (f'If the site is blocking scripts, save {PRODUCE_URL} from a browser and run: '
               'uv run api/parse_script.py --from-file page.html')


def grab_produce(url=PRODUCE_URL):
    """Return the page HTML, raising requests.RequestException on any failure."""
    r = requests.get(url, timeout=REQUEST_TIMEOUT)
    r.raise_for_status()
    return r.text


def parse_datatable_attributes(html):
    # Parse the HTML content using BeautifulSoup
    soup = BeautifulSoup(html, 'html.parser')
    
    # Initialize a list to store the extracted data
    items = []

    for row in soup.find_all('tr'):
        # Extract the name of the item (usually within the first div with a specific class)
        name_div = row.find('div', class_='col-sm-12 col-xs-6')
        if name_div:
            full_name = name_div.get_text(strip=True)
            # Split the name into 'name' and 'brand'
            if '-' in full_name:
                name, brand = [part.strip() for part in full_name.split('-', 1)]  # Split at first hyphen
            else:
                name = full_name
                brand = full_name  # If no hyphen, set brand equal to name
        else:
            continue  # If there's no name, skip this row
        
        # Extract the price and unit (usually in the second div with a specific class)
        price_div = row.find('div', class_='visible-xs-block col-xs-6')
        if price_div:
            # Use regex to correctly extract the price and unit
            price_match = re.search(r'(\$\d+\.\d{2})\s*(.*)', price_div.get_text(strip=True))
            if price_match:
                price = price_match.group(1)  # Extract the price (e.g., $3.29)
                other_info = price_match.group(2)  # Extract the rest of the information
                # Now, extract the price unit (if available)
                unit_div = price_div.find('div', class_='pbasis')
                unit = unit_div.get_text(strip=True) if unit_div else other_info.strip()  # Use other info as fallback
            else:
                continue  # If no valid price found, skip
        else:
            continue  # If there's no price information, skip this row

        # Append the extracted data to the items list
        items.append({
            'name': name,
            'brand': brand,
            'price': price,
            'unit': unit
        })

    return items


def parse_price_date(html):
    """Return the date the page says its prices are for, or None if it has none."""
    match = PRICE_DATE_PATTERN.search(html)
    if not match:
        return None
    try:
        return datetime.strptime(match.group(1), '%B %d, %Y').date()
    except ValueError:
        return None


def saved_price_date():
    """Return the date of the saved prices, or None if missing or unknown."""
    if not ITEM_DUMP.exists() or not SITE_DUMP.exists():
        return None
    return parse_price_date(SITE_DUMP.read_text(encoding='utf-8'))


def replace_file(path, text):
    # Write then rename, so an interrupted run can't leave a half-written file
    temp = path.with_name(path.name + '.tmp')
    temp.write_text(text, encoding='utf-8')
    temp.replace(path)


def save_page(html):
    """Save the page and its items, raising ValueError if it has no produce."""
    items = parse_datatable_attributes(html)
    if not items:
        raise ValueError('no produce found in the page')
    # The page holds the price date, so it goes last: if interrupted, we refresh again
    replace_file(ITEM_DUMP, json.dumps(items, indent=2))
    replace_file(SITE_DUMP, html)
    return len(items)


def refresh_if_stale(today=None):
    """Download prices if the saved ones aren't for today, keeping them on failure.

    Returns a message describing the prices in use. Raises RuntimeError if the
    download fails and there are no saved prices to fall back on.
    """
    today = today or date.today()
    saved = saved_price_date()
    if saved and saved >= today:
        return f'Prices are up to date ({saved}).'

    age = f'from {saved} ({(today - saved).days} days old)' if saved else 'of unknown date'
    try:
        html = grab_produce()
        latest = parse_price_date(html)
        if saved and latest and latest <= saved:
            return f'No newer prices available; using prices {age}.'
        count = save_page(html)
    except (requests.RequestException, ValueError) as err:
        if not ITEM_DUMP.exists():
            raise RuntimeError(f'Could not download prices: {err}\n{IMPORT_HINT}') from err
        return f'WARNING: could not update prices: {err}\nUsing saved prices {age}. {IMPORT_HINT}'
    return f"Downloaded {count} prices for {latest or 'an unknown date'}."


def main():
    parser = argparse.ArgumentParser(description='Update item_dump.json with coop produce prices.')
    parser.add_argument('--from-file', type=Path, metavar='HTML',
                        help='parse a saved copy of the produce page instead of downloading it')
    args = parser.parse_args()

    try:
        html = args.from_file.read_text(encoding='utf-8') if args.from_file else grab_produce()
        count = save_page(html)
    except (requests.RequestException, OSError, ValueError) as err:
        sys.exit(f'Could not update prices: {err}\nExisting prices were left unchanged. {IMPORT_HINT}')
    print(f"Saved {count} prices for {parse_price_date(html) or 'an unknown date'}")


if __name__ == '__main__':
    main()

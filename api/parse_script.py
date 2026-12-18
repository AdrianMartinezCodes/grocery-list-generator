import argparse
import json
import re
import sys
from pathlib import Path

import requests
from bs4 import BeautifulSoup


PRODUCE_URL = 'https://www.foodcoop.com/produce/'
REQUEST_TIMEOUT = 20  # seconds
API_DIR = Path(__file__).resolve().parent
SITE_DUMP = API_DIR / 'site_dump.txt'
ITEM_DUMP = API_DIR / 'item_dump.json'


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


def main():
    parser = argparse.ArgumentParser(description='Update item_dump.json with coop produce prices.')
    parser.add_argument('--from-file', type=Path, metavar='HTML',
                        help='parse a saved copy of the produce page instead of downloading it')
    args = parser.parse_args()

    try:
        if args.from_file:
            html = args.from_file.read_text(encoding='utf-8')
        else:
            html = grab_produce()
    except (requests.RequestException, OSError, UnicodeDecodeError) as err:
        sys.exit(f'Could not get the produce page: {err}\n'
                 'Existing prices were left unchanged. If the site is blocking scripts, save '
                 f'{PRODUCE_URL} from a browser and pass it with --from-file.')

    items = parse_datatable_attributes(html)
    if not items:
        sys.exit('No produce found in the page. Existing prices were left unchanged.')

    # Only overwrite the previous data once the new page is known to be good
    SITE_DUMP.write_text(html, encoding='utf-8')
    ITEM_DUMP.write_text(json.dumps(items, indent=2), encoding='utf-8')
    print(f'Saved {len(items)} items to {ITEM_DUMP.name}')


if __name__ == '__main__':
    main()

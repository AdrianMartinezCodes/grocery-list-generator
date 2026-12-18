import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import requests

import match_produce as mp
import parse_script
from pick_recipes import pick_random_recipes


def item(name, brand, price, unit):
    return {'name': name, 'brand': brand, 'price': price, 'unit': unit}


PRODUCE = [
    item('Carrots', 'baby local orange bag or bunch organic', '$8.19', 'each'),
    item('Carrots', '1# bags organic', '$1.17', 'each'),
    item('Carrots', 'loose orange organic', '$1.88', 'per pound'),
    item('Eggplant', 'organic', '$2.58', 'per pound'),
    item('Mushroom', 'beech loose organic', '$10.86', 'per pound'),
    item('Mushroom', 'white loose organic', '$4.62', 'per pound'),
    item('Squash', 'acorn organic', '$1.39', 'per pound'),
    item('Squash', 'butternut diced organic', '$4.75', 'each'),
    item('Squash', 'butternut organic', '$1.47', 'per pound'),
    item('Basil conventional BUNCH', 'Basil conventional BUNCH', '$2.79', 'per bunch'),
]


def recipe(name, quantity, unit):
    return {'ingredients': [{'name': name, 'quantity': quantity, 'unit': unit, 'category': 'produce'}]}


class QuantityTests(unittest.TestCase):
    def test_valid(self):
        for text, expected in [(2, 2), (0.33, 0.33), ('1/4', 0.25), ('1 1/2', 1.5), ('.5', 0.5)]:
            self.assertAlmostEqual(mp.parse_quantity(text), expected)

    def test_invalid_is_rejected_not_executed(self):
        for text in ['__import__("os").getcwd()', '2**3', '1/0', '-1', '0', '', '1e999999', None]:
            self.assertIsNone(mp.parse_quantity(text), text)


class GroceryListTests(unittest.TestCase):
    def build(self, *recipes):
        return mp.calculate_grocery_list({str(i): r for i, r in enumerate(recipes)}, PRODUCE)

    def test_converts_units_and_multiplies_by_price(self):
        result = self.build(recipe('mushroom', 5, 'each'))
        self.assertAlmostEqual(result['produce_totals']['mushroom']['total_quantity'], 0.2)
        self.assertEqual(result['total_cost'], 0.92)

    def test_single_carrots_are_not_priced_as_bags(self):
        entry = self.build(recipe('carrots', 2, 'each'))['produce_totals']['carrot']
        self.assertEqual(entry['item'], 'Carrots loose orange organic')
        self.assertEqual(entry['cost'], 0.56)

    def test_butternut_squash_is_not_acorn(self):
        for quantity, unit in [(3.5, 'pounds'), (1, 'each')]:
            totals = self.build(recipe('butternut squash', quantity, unit))['produce_totals']
            self.assertIn('butternut', totals['butternut squash']['item'])

    def test_eggs_are_reported_missing_not_matched_to_eggplant(self):
        result = self.build(recipe('eggs', 2, 'whole'))
        self.assertEqual(result['produce_totals'], {})
        self.assertEqual(result['unpriced'][0]['reason'], 'not in the produce list')

    def test_unknown_conversion_is_reported(self):
        result = self.build(recipe('eggplant', 1, 'each'))
        self.assertEqual(result['total_cost'], 0)
        self.assertEqual(result['unpriced'][0]['reason'], 'no usable unit conversion')

    def test_same_ingredient_is_totalled_across_recipes(self):
        result = self.build(recipe('basil', 2, 'cups'), recipe('basil', 2, 'cup'))
        self.assertEqual(result['produce_totals']['basil']['total_quantity'], 2)
        self.assertEqual(result['total_cost'], 5.58)


class PickRecipeTests(unittest.TestCase):
    def test_desserts_are_excluded(self):
        recipes = json.loads((mp.API_DIR / 'recipes.json').read_text(encoding='utf-8'))
        count = sum(not r['Dessert'] for r in recipes.values())
        self.assertNotIn('banana_bread', pick_random_recipes(recipes, count, False))


class ParseScriptTests(unittest.TestCase):
    ROW = ('<table><tr><td><div class="col-sm-12 col-xs-6">Squash-butternut organic</div>'
           '<div class="visible-xs-block col-xs-6">$1.47 <div class="pbasis">per pound</div></div>'
           '</td></tr></table>')

    def run_main(self, folder, *args, **get):
        with mock.patch.object(parse_script, 'SITE_DUMP', folder / 'site.txt'), \
                mock.patch.object(parse_script, 'ITEM_DUMP', folder / 'items.json'), \
                mock.patch.object(sys, 'argv', ['parse_script.py', *args]), \
                mock.patch.object(requests, 'get', **get), mock.patch('builtins.print'):
            parse_script.main()

    def test_failures_keep_existing_prices(self):
        blocked = requests.Response()
        blocked.status_code = 403
        empty = requests.Response()
        empty.status_code = 200
        empty._content = b'<html></html>'
        for get in [{'return_value': blocked}, {'return_value': empty},
                    {'side_effect': requests.Timeout('slow')}]:
            with tempfile.TemporaryDirectory() as tmp:
                folder = Path(tmp)
                (folder / 'items.json').write_text('old')
                with self.assertRaises(SystemExit):
                    self.run_main(folder, **get)
                self.assertEqual((folder / 'items.json').read_text(), 'old')

    def test_import_saved_page(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            (folder / 'page.html').write_text(self.ROW)
            self.run_main(folder, '--from-file', str(folder / 'page.html'))
            self.assertEqual(json.loads((folder / 'items.json').read_text()),
                             [item('Squash', 'butternut organic', '$1.47', 'per pound')])


if __name__ == '__main__':
    unittest.main()

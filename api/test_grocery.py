import json
import sys
import tempfile
import unittest
from datetime import date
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



class RefreshTests(unittest.TestCase):
    TODAY = date(2024, 10, 2)

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.site, self.items = Path(tmp.name) / 'site.txt', Path(tmp.name) / 'items.json'
        for name, value in [('SITE_DUMP', self.site), ('ITEM_DUMP', self.items)]:
            patcher = mock.patch.object(parse_script, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)

    def page(self, day):
        return f'<p>Prices for Monday, {day}</p>' + ParseScriptTests.ROW

    def save(self, day):
        self.site.write_text(self.page(day))
        self.items.write_text('old')

    def refresh(self, **grab):
        with mock.patch.object(parse_script, 'grab_produce', **grab) as grabbed:
            return parse_script.refresh_if_stale(self.TODAY), grabbed

    def test_current_prices_are_not_downloaded(self):
        self.save('October 2, 2024')
        _, grabbed = self.refresh()
        grabbed.assert_not_called()

    def test_stale_prices_are_replaced_by_newer(self):
        self.save('September 30, 2024')
        self.refresh(return_value=self.page('October 2, 2024'))
        self.assertIn('butternut', self.items.read_text())
        self.assertEqual(parse_script.saved_price_date(), self.TODAY)

    def test_prices_are_kept_if_site_has_nothing_newer(self):
        self.save('September 30, 2024')
        message, _ = self.refresh(return_value=self.page('September 30, 2024'))
        self.assertIn('No newer prices', message)
        self.assertEqual(self.items.read_text(), 'old')

    def test_failed_refresh_warns_and_keeps_prices(self):
        for grab in [{'side_effect': requests.HTTPError('403')}, {'return_value': '<html></html>'}]:
            self.save('September 30, 2024')
            message, _ = self.refresh(**grab)
            self.assertIn('WARNING', message)
            self.assertIn('2 days old', message)
            self.assertEqual(self.items.read_text(), 'old')

    def test_first_run_downloads_or_fails_clearly(self):
        with self.assertRaises(RuntimeError):
            self.refresh(side_effect=requests.Timeout('slow'))
        self.refresh(return_value=self.page('October 2, 2024'))
        self.assertTrue(self.items.exists())


if __name__ == '__main__':
    unittest.main()

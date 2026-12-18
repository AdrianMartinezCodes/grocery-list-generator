import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from fastapi.testclient import TestClient

import add_recipe
import parse_script
import test_grocery
import web
from test_grocery import PRODUCE, recipe

ORIGIN = {'origin': 'http://localhost'}


class WebTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        folder = Path(tmp.name)
        self.recipes, self.items = folder / 'recipes.json', folder / 'items.json'
        self.recipes.write_text(json.dumps({
            'Mushroom <b>stew</b>': {**recipe('mushroom', 5, 'each'), 'Dessert': False},
            'Cake': {**recipe('carrots', 2, 'each'), 'Dessert': True},
        }))
        self.items.write_text(json.dumps(PRODUCE))
        for module, name, value in [(add_recipe, 'RECIPES_FILE', self.recipes),
                                    (parse_script, 'ITEM_DUMP', self.items),
                                    (parse_script, 'SITE_DUMP', folder / 'site.txt')]:
            patcher = mock.patch.object(module, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)
        web.app.state.editable = True
        self.addCleanup(setattr, web.app.state, 'editable', False)
        # Not used as a context manager, so the startup price check doesn't run
        self.client = TestClient(web.app, base_url='http://localhost', follow_redirects=False)

    def save(self, headers=ORIGIN, **fields):
        data = {'name': 'Soup', 'item_name': ['carrots', 'salt'], 'item_quantity': ['1 1/2', ''],
                'item_unit': ['pound', ''], 'item_category': ['produce', 'pantry'], 'item_notes': ['', ''], **fields}
        return self.client.post('/recipes', data=data, headers=headers)

    def test_pages_load_with_security_headers(self):
        for path in ['/', '/recipes', '/prices', '/health']:
            response = self.client.get(path)
            self.assertEqual(response.status_code, 200, path)
            self.assertIn("default-src 'none'", response.headers['content-security-policy'])

    def test_plan_prices_chosen_recipes_and_escapes_names(self):
        response = self.client.get('/', params={'r': ['Mushroom <b>stew</b>', 'missing']})
        self.assertIn('$0.92', response.text)
        self.assertNotIn('<b>stew', response.text)

    def test_shuffle_skips_desserts_and_limits_count(self):
        for n in (-1, 1, 99):
            location = self.client.get('/shuffle', params={'n': n}).headers['location']
            self.assertNotIn('Cake', location)
            self.assertEqual('Mushroom' in location, n > 0)

    def test_save_recipe(self):
        self.assertEqual(self.save(source='javascript:alert(1)').status_code, 303)
        saved = json.loads(self.recipes.read_text())['Soup']
        self.assertEqual([i['quantity'] for i in saved['ingredients']], [1.5, None])
        self.assertNotIn('source', saved)
        self.assertIn('Soup', self.client.get('/recipes').text)

    def test_invalid_or_duplicate_recipe_is_not_saved(self):
        before = self.recipes.read_text()
        for fields in [{'name': ''}, {'name': 'cake'}, {'item_quantity': ['lots', '']}, {'item_name': ['', '']},
                       {'item_unit': ['pound']}]:
            self.assertEqual(self.save(**fields).status_code, 400, fields)
        self.assertEqual(self.recipes.read_text(), before)
        self.assertEqual(self.save(name='cake', replace='true').status_code, 303)

    def test_review_typed_and_uploaded_recipes(self):
        typed = self.client.post('/recipes/review', data={'name': 'Soup', 'ingredients': '2 carrots\n1 tsp salt'},
                                 headers=ORIGIN)
        self.assertIn('value="carrots"', typed.text)
        bad = self.client.post('/recipes/review', files={'file': ('a.html', b'<html></html>')}, headers=ORIGIN)
        self.assertEqual(bad.status_code, 400)
        self.assertIn('No recipe data', bad.text)
        nyt = self.client.post('/recipes/review', data={'url': 'https://cooking.nytimes.com/x'}, headers=ORIGIN)
        self.assertIn('uploading the file', nyt.text)

    def test_upload_prices(self):
        before = self.items.read_text()
        for bad in (b'<html></html>', b'\xff\xfe'):
            response = self.client.post('/prices', files={'file': ('a.html', bad)}, headers=ORIGIN)
            self.assertEqual(response.status_code, 400)
        self.assertEqual(self.items.read_text(), before)
        good = self.client.post('/prices', files={'file': ('a.html', test_grocery.ParseScriptTests.ROW)}, headers=ORIGIN)
        self.assertEqual(good.status_code, 303)
        self.assertEqual(len(json.loads(self.items.read_text())), 1)

    def test_unsafe_requests_are_rejected(self):
        before = self.recipes.read_text()
        for headers in [{}, {'origin': 'https://evil.example'}, {'origin': 'null'}]:
            self.assertEqual(self.save(headers=headers).status_code, 403)
        rebound = {'host': 'evil.example', 'origin': 'http://evil.example'}
        self.assertEqual(self.save(headers=rebound).status_code, 400)
        with mock.patch.object(web, 'MAX_BODY_BYTES', 10):
            self.assertEqual(self.save().status_code, 413)
        self.assertEqual(self.recipes.read_text(), before)

    def test_hosted_mode_is_read_only(self):
        web.app.state.editable = False
        self.assertEqual(self.save().status_code, 403)
        self.assertNotIn('Add a recipe', self.client.get('/recipes').text)
        self.assertEqual(self.client.get('/', headers={'host': 'teamayejay.com'}).status_code, 200)

    def test_missing_prices(self):
        self.items.unlink()
        for path in ['/?r=Cake', '/prices']:
            self.assertEqual(self.client.get(path).status_code, 200)


if __name__ == '__main__':
    unittest.main()

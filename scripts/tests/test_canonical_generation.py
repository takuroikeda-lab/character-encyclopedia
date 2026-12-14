import io
import json
from pathlib import Path
import shutil
import sys
import tempfile
import unittest
from unittest.mock import patch
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from PIL import Image
from generate_canonical import generate, brief_for, MARKER, KEY_ORDER
from character_import import apply, audit, next_id

REPO = Path(__file__).resolve().parents[2]


class FakeGemini:
    def __init__(self, accepted=True, slug='daily-test-only', nameJa='テスト', nameEn='DAILY TEST'):
        self.calls = 0
        self.accepted = accepted
        self.ident = dict(slug=slug, nameJa=nameJa, nameEn=nameEn)
        self.prompts = []

    def structured(self, model, inputs, schema):
        self.calls += 1
        self.prompts.append(inputs[0]['text'])
        if 'accepted' in schema['properties']:
            return {'accepted': self.accepted, 'issues': [] if self.accepted else ['limb mismatch']}
        plan = {k: 'fixture' for k in schema['required']}
        plan.update(self.ident, emotionTheme=['反骨', '好奇心', '優しさ'], comicIdeas=['一。→二。', '三。→四。', '五。→六。'],
                    id=1, verified=True, provenance='canonical', images={'main': '/characters/001/main.webp'})
        return plan

    def image(self, model, inputs, aspect):
        self.calls += 1
        self.prompts.append(inputs[0]['text'])
        size = (1376, 768) if aspect == '16:9' else (640, 800)
        out = io.BytesIO()
        Image.new('RGB', size, 'orange').save(out, 'PNG')
        return out.getvalue()


class CanonicalGenerationTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        for directory in ('public', 'config', 'prompts'):
            shutil.copytree(REPO / directory, self.root / directory)
        self.out = self.root / 'output/run'

    def snapshot(self):
        return {str(p.relative_to(self.root)): p.read_bytes() for p in (self.root / 'public').rglob('*') if p.is_file()}

    def test_generate_then_import_appends_next_canonical_id_only(self):
        rows, numbering = audit(self.root)
        expected = next_id(rows, numbering)
        before = self.snapshot()
        client = FakeGemini()
        package = generate(self.root, self.out, client, '2027-01-05')
        self.assertEqual(client.calls, 5)
        self.assertEqual(before, self.snapshot())
        apply(self.root, package)
        after, numbering = audit(self.root)
        new = after[-1]
        self.assertEqual(new['id'], expected)
        self.assertNotIn(expected, range(19, 29))
        self.assertEqual(list(new), list(KEY_ORDER))
        self.assertEqual(set(new), set(rows[-1]))
        self.assertTrue(new['verified'])
        self.assertEqual(new['provenance'], 'original-2027-01-05')
        self.assertTrue(new['imageSource'].startswith(MARKER))
        self.assertEqual(new['images']['normal'], f'/characters/{expected:03d}/a.webp')
        self.assertEqual(numbering['reservedUnassignedIds'], list(range(19, 29)))
        self.assertEqual(after[:-1], rows)
        for path, data in before.items():
            if path not in ('public/characters.json', 'public/numbering-audit.json'):
                self.assertEqual(data, (self.root / path).read_bytes())

    def test_model_cannot_set_id_status_or_paths(self):
        package = generate(self.root, self.out, FakeGemini(), '2027-01-05')
        entry = json.loads((self.out / 'character.json').read_text())
        self.assertNotEqual(entry['id'], 1)
        self.assertEqual(entry['status'], 'MAYBE')
        self.assertTrue(entry['images']['main'].startswith(f"/characters/{entry['id']:03d}/"))
        self.assertTrue(package.name.startswith(f"{entry['id']:03d}-"))

    def test_one_per_day_skips_without_api_calls(self):
        registry = self.root / 'public/characters.json'
        rows = json.loads(registry.read_text())
        day = rows[-1]['provenance'].replace('original-', '')
        client = FakeGemini()
        self.assertIsNone(generate(self.root, self.out, client, day))
        self.assertEqual(client.calls, 0)
        self.assertFalse(self.out.exists())

    def test_duplicate_identity_rejected(self):
        rows = json.loads((self.root / 'public/characters.json').read_text())
        for key in ('slug', 'nameJa', 'nameEn'):
            ident = dict(slug='fresh-slug', nameJa='新規', nameEn='FRESH')
            ident[key] = rows[5][key]
            with self.assertRaisesRegex(ValueError, 'Duplicate'):
                generate(self.root, self.root / ('out-' + key), FakeGemini(**ident), '2027-01-05')

    def test_budget_cap_blocks_before_api(self):
        config = self.root / 'config/canonical-automation.json'
        data = json.loads(config.read_text())
        data['monthlyBudgetUsd'] = 0.1
        config.write_text(json.dumps(data))
        client = FakeGemini()
        with self.assertRaisesRegex(ValueError, 'budget'):
            generate(self.root, self.out, client, '2027-01-05')
        self.assertEqual(client.calls, 0)

    def test_review_warning_does_not_block(self):
        with patch('sys.stdout', io.StringIO()) as output:
            package = generate(self.root, self.out, FakeGemini(False), '2027-01-05')
        self.assertTrue(package.exists())
        self.assertIn('limb mismatch', output.getvalue())
        manifest = json.loads((self.out / 'manifest.json').read_text())
        self.assertEqual(manifest['review'], 'automated-warning')

    def test_seasonal_style_only_until_end_date(self):
        config = json.loads((self.root / 'config/canonical-automation.json').read_text())
        self.assertIn('2000年代', brief_for(self.root, config, '2026-12-15'))
        self.assertIn('2000年代', brief_for(self.root, config, '2026-12-31'))
        self.assertNotIn('2000年代', brief_for(self.root, config, '2027-01-01'))

    def test_existing_output_preserved(self):
        self.out.mkdir(parents=True)
        with self.assertRaisesRegex(ValueError, 'already exists'):
            generate(self.root, self.out, FakeGemini(), '2027-01-05')


if __name__ == '__main__':
    unittest.main()

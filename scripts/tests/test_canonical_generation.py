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


class FakeOpenAI:
    def __init__(self, fail_on=()):
        self.calls = []
        self.fail_on = fail_on

    def image(self, model, prompt, refs, aspect, quality='high'):
        self.calls.append((model, aspect, quality, len(refs)))
        if len(self.calls) in self.fail_on:
            raise RuntimeError('simulated OpenAI outage')
        size = (1536, 1024) if aspect == '16:9' else (1024, 1536)
        out = io.BytesIO()
        Image.new('RGB', size, 'purple').save(out, 'PNG')
        for ref in refs:
            self.assertPng(ref)
        return out.getvalue()

    @staticmethod
    def assertPng(data):
        assert data[:8] == b'\x89PNG\r\n\x1a\n'


class PaymentRequiredGemini(FakeGemini):
    def structured(self, model, inputs, schema):
        self.calls += 1
        raise RuntimeError('Gemini API HTTP 402; check API key, billing, model access and quota')

    def image(self, model, inputs, aspect):
        self.calls += 1
        raise RuntimeError('Gemini API HTTP 402')


class FakeOpenAIText:
    def __init__(self, fail_review=False):
        self.calls = 0
        self.fail_review = fail_review
        self.inner = FakeGemini()

    def structured(self, inputs, schema):
        self.calls += 1
        if self.fail_review and 'accepted' in schema['properties']:
            raise RuntimeError('reviewer down')
        return self.inner.structured('openai', inputs, schema)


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

    def test_openai_images_with_gemini_text(self):
        gemini, openai = FakeGemini(), FakeOpenAI()
        with patch('sys.stdout', io.StringIO()):
            package = generate(self.root, self.out, gemini, '2027-01-05', openai=openai)
        self.assertEqual(gemini.calls, 2)  # plan + review only
        self.assertEqual([c[1] for c in openai.calls], ['4:5', '4:5', '16:9'])
        self.assertEqual([c[3] for c in openai.calls], [0, 1, 3])
        self.assertTrue(all(c[0] == 'gpt-image-2' and c[2] == 'high' for c in openai.calls))
        entry = json.loads((self.out / 'character.json').read_text())
        self.assertIn('gpt-image-2 (high)', entry['imageSource'])
        with Image.open(self.out / 'main.webp') as im:
            self.assertEqual(im.size, (1536, 1024))
        apply(self.root, package)

    def test_openai_failure_falls_back_to_gemini_per_image(self):
        gemini, openai = FakeGemini(), FakeOpenAI(fail_on=(2,))
        with patch('sys.stdout', io.StringIO()) as output:
            generate(self.root, self.out, gemini, '2027-01-05', openai=openai)
        self.assertIn('falling back to Gemini', output.getvalue())
        self.assertEqual(gemini.calls, 3)
        manifest = json.loads((self.out / 'manifest.json').read_text())
        self.assertEqual(manifest['imageModels'], ['gpt-image-2 (high)', 'gemini-nano-banana-2.1', 'gpt-image-2 (high)'])

    def test_failed_runs_count_against_monthly_budget(self):
        client = FakeGemini()
        # 25 USD / 0.6 USD: 41 attempts fit, so 41 failed runs leave no room for another paid attempt.
        with self.assertRaisesRegex(ValueError, 'budget'):
            generate(self.root, self.out, client, '2027-01-05', failed_runs=41)
        self.assertEqual(client.calls, 0)
        generate(self.root, self.out, client, '2027-01-05', failed_runs=40)

    def test_gemini_402_falls_back_to_openai_text_and_images(self):
        gemini, openai, text_client = PaymentRequiredGemini(), FakeOpenAI(), FakeOpenAIText()
        with patch('sys.stdout', io.StringIO()) as output:
            package = generate(self.root, self.out, gemini, '2027-01-05', openai=openai, openai_text=text_client)
        self.assertIn('falling back to OpenAI text', output.getvalue())
        self.assertEqual(text_client.calls, 2)
        self.assertEqual(len(openai.calls), 3)
        manifest = json.loads((self.out / 'manifest.json').read_text())
        self.assertEqual(manifest['textModels'], ['settings: OpenAI text', 'review: OpenAI text'])
        entry = json.loads((self.out / 'character.json').read_text())
        self.assertIn('settings: OpenAI text', entry['imageSource'])
        apply(self.root, package)

    def test_gemini_402_without_openai_text_fails_cleanly(self):
        with self.assertRaisesRegex(RuntimeError, '402'):
            generate(self.root, self.out, PaymentRequiredGemini(), '2027-01-05', openai=FakeOpenAI())

    def test_unavailable_review_does_not_block(self):
        with patch('sys.stdout', io.StringIO()) as output:
            package = generate(self.root, self.out, PaymentRequiredGemini(), '2027-01-05', openai=FakeOpenAI(),
                               openai_text=FakeOpenAIText(fail_review=True))
        self.assertTrue(package.exists())
        self.assertIn('Visual review unavailable', output.getvalue())
        manifest = json.loads((self.out / 'manifest.json').read_text())
        self.assertEqual(manifest['review'], 'automated-warning')

    def test_existing_output_preserved(self):
        self.out.mkdir(parents=True)
        with self.assertRaisesRegex(ValueError, 'already exists'):
            generate(self.root, self.out, FakeGemini(), '2027-01-05')


if __name__ == '__main__':
    unittest.main()

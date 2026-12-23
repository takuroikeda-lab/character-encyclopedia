import base64
import io
import json
from pathlib import Path
import sys
import unittest
from unittest.mock import patch
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from openai_images import OpenAIImages, OpenAIText
import urllib.error


class FakeResponse(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


class OpenAIImagesTests(unittest.TestCase):
    def setUp(self):
        self.requests = []

    def fake_urlopen(self, request, timeout=None):
        self.requests.append(request)
        return FakeResponse(json.dumps({'data': [{'b64_json': base64.b64encode(b'IMG').decode()}]}).encode())

    def test_generation_and_edit_requests(self):
        client = OpenAIImages('sk-test')
        with patch('urllib.request.urlopen', self.fake_urlopen):
            self.assertEqual(client.image('gpt-image-2', 'draw', [], '4:5', 'high'), b'IMG')
            self.assertEqual(client.image('gpt-image-2', 'edit', [b'\x89PNGa', b'\x89PNGb'], '16:9', 'high'), b'IMG')
        gen, edit = self.requests
        self.assertTrue(gen.full_url.endswith('/images/generations'))
        body = json.loads(gen.data)
        self.assertEqual((body['model'], body['size'], body['quality']), ('gpt-image-2', '1024x1536', 'high'))
        self.assertEqual(gen.get_header('Authorization'), 'Bearer sk-test')
        self.assertTrue(edit.full_url.endswith('/images/edits'))
        self.assertIn(b'name="image[]"', edit.data)
        self.assertEqual(edit.data.count(b'name="image[]"'), 2)
        self.assertIn(b'1536x1024', edit.data)

    def test_call_limit_and_missing_key(self):
        with self.assertRaises(ValueError):
            OpenAIImages('')
        client = OpenAIImages('sk-test', max_calls=1)
        with patch('urllib.request.urlopen', self.fake_urlopen):
            client.image('gpt-image-2', 'x', [], '1:1')
            with self.assertRaisesRegex(RuntimeError, 'limit'):
                client.image('gpt-image-2', 'x', [], '1:1')


class OpenAITextTests(unittest.TestCase):
    def test_structured_request_and_unknown_model_fallback(self):
        seen = []

        def urlopen(request, timeout=None):
            body = json.loads(request.data)
            seen.append(body)
            if body['model'] == 'missing-model':
                raise urllib.error.HTTPError(request.full_url, 404, 'nf', {}, io.BytesIO(b'{"error":{"message":"The model does not exist"}}'))
            return FakeResponse(json.dumps({'choices': [{'message': {'content': '{"accepted": true, "issues": []}'}}]}).encode())

        client = OpenAIText('sk-test', ['missing-model', 'gpt-5.6-luna'])
        with patch('urllib.request.urlopen', urlopen):
            result = client.structured([{'type': 'text', 'text': 'review'}, {'type': 'image', 'mime_type': 'image/webp', 'data': 'QUJD'}],
                                       {'type': 'object', 'properties': {'accepted': {'type': 'boolean'}}})
        self.assertEqual(result, {'accepted': True, 'issues': []})
        self.assertEqual([b['model'] for b in seen], ['missing-model', 'gpt-5.6-luna'])
        content = seen[1]['messages'][0]['content']
        self.assertEqual(content[1]['image_url']['url'], 'data:image/webp;base64,QUJD')
        self.assertEqual(seen[1]['response_format']['type'], 'json_schema')

    def test_non_model_error_stops(self):
        def urlopen(request, timeout=None):
            raise urllib.error.HTTPError(request.full_url, 429, 'quota', {}, io.BytesIO(b'{"error":"rate limit"}'))
        client = OpenAIText('sk-test', ['a', 'b'])
        with patch('urllib.request.urlopen', urlopen):
            with self.assertRaisesRegex(RuntimeError, '429'):
                client.structured([{'type': 'text', 'text': 'x'}], {'type': 'object'})
        self.assertEqual(client.calls, 1)


if __name__ == '__main__':
    unittest.main()

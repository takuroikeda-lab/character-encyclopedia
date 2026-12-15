"""Minimal OpenAI Image API client (generations / edits) using only the standard library."""
import base64
import json
import urllib.error
import urllib.request
import uuid

API = 'https://api.openai.com/v1/images/'
# Standard sizes priced per image for GPT image models.
SIZES = {'4:5': '1024x1536', '2:3': '1024x1536', '16:9': '1536x1024', '3:2': '1536x1024', '1:1': '1024x1024'}


class OpenAIImages:
    def __init__(self, key, max_calls=3):
        if not key:
            raise ValueError('OPENAI_API_KEY is not configured')
        self.key = key
        self.max_calls = max_calls
        self.calls = 0

    def _post(self, url, body, content_type):
        if self.calls >= self.max_calls:
            raise RuntimeError('OpenAI image call limit reached')
        self.calls += 1
        request = urllib.request.Request(url, data=body, method='POST', headers={
            'Authorization': 'Bearer ' + self.key, 'Content-Type': content_type,
            'User-Agent': 'character-encyclopedia-generator/1.0'})
        try:
            with urllib.request.urlopen(request, timeout=300) as response:
                data = json.load(response)
        except urllib.error.HTTPError as error:
            detail = error.read().decode('utf-8', 'replace')[:300]
            raise RuntimeError(f'OpenAI image API HTTP {error.code}: {detail}') from None
        items = data.get('data') or []
        if not items or not items[0].get('b64_json'):
            raise RuntimeError('OpenAI image API returned no image')
        return base64.b64decode(items[0]['b64_json'])

    def image(self, model, prompt, refs, aspect, quality='high'):
        size = SIZES[aspect]
        if not refs:
            body = json.dumps({'model': model, 'prompt': prompt, 'size': size, 'quality': quality, 'n': 1}).encode()
            return self._post(API + 'generations', body, 'application/json')
        boundary = 'ce' + uuid.uuid4().hex
        parts = []
        for name, value in (('model', model), ('prompt', prompt), ('size', size), ('quality', quality), ('n', '1')):
            parts.append(f'--{boundary}\r\nContent-Disposition: form-data; name="{name}"\r\n\r\n{value}\r\n'.encode())
        for index, data in enumerate(refs):
            parts.append(f'--{boundary}\r\nContent-Disposition: form-data; name="image[]"; filename="ref{index}.png"\r\n'
                         'Content-Type: image/png\r\n\r\n'.encode() + data + b'\r\n')
        parts.append(f'--{boundary}--\r\n'.encode())
        return self._post(API + 'edits', b''.join(parts), 'multipart/form-data; boundary=' + boundary)

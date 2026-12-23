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


class OpenAIText:
    """Structured JSON via Chat Completions, used when Gemini text calls fail. Tries models in order."""

    def __init__(self, key, models, max_calls=4):
        if not key:
            raise ValueError('OPENAI_API_KEY is not configured')
        self.key = key
        self.models = list(models)
        self.max_calls = max_calls
        self.calls = 0

    @staticmethod
    def _content(inputs):
        content = []
        for part in inputs:
            if part.get('type') == 'text':
                content.append({'type': 'text', 'text': part['text']})
            elif part.get('type') == 'image':
                content.append({'type': 'image_url', 'image_url': {'url': f"data:{part['mime_type']};base64,{part['data']}"}})
        return content

    def structured(self, inputs, schema):
        last = None
        for model in self.models:
            if self.calls >= self.max_calls:
                raise RuntimeError('OpenAI text call limit reached')
            self.calls += 1
            body = json.dumps({'model': model, 'messages': [{'role': 'user', 'content': self._content(inputs)}],
                               'response_format': {'type': 'json_schema', 'json_schema': {'name': 'result', 'schema': schema, 'strict': False}}}).encode()
            request = urllib.request.Request('https://api.openai.com/v1/chat/completions', data=body, method='POST', headers={
                'Authorization': 'Bearer ' + self.key, 'Content-Type': 'application/json',
                'User-Agent': 'character-encyclopedia-generator/1.0'})
            try:
                with urllib.request.urlopen(request, timeout=240) as response:
                    data = json.load(response)
                return json.loads(data['choices'][0]['message']['content'])
            except urllib.error.HTTPError as error:
                detail = error.read().decode('utf-8', 'replace')[:300]
                last = RuntimeError(f'OpenAI text API HTTP {error.code} ({model}): {detail}')
                # Try the next model only when this one is unknown or unsupported; other errors stop here.
                if error.code not in (400, 404) or 'model' not in detail.lower():
                    raise last from None
        raise last or RuntimeError('No OpenAI text model configured')

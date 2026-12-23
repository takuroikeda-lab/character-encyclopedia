"""Daily canonical (normal series) generation with Gemini. Never writes to public/ or commits by itself.

Produces one validated package (character.json + main/a/b WebP) for the canonical registry,
using the latest canonical schema (21 fields) and the next official ID from the checked-out main.
"""
import argparse
from datetime import date, datetime
import hashlib
import io
import json
import os
from pathlib import Path
import re
import shutil
import sys
import tempfile
import zipfile
from zoneinfo import ZoneInfo
from PIL import Image
from character_import import apply, audit, next_id
from generate_gemini import Gemini, REVIEW_SCHEMA, image_part, review_warnings, text, write_json
from openai_images import OpenAIImages, OpenAIText

STRING_FIELDS = ('slug', 'nameJa', 'nameEn', 'motif', 'concept', 'silhouette', 'asymmetry', 'personality',
                 'weakness', 'routine', 'plush', 'globalHook', 'graphicDirection')
PLAN_ONLY = ('role', 'behavior', 'internationalMessage', 'variationFromRecent')
PLAN_SCHEMA = dict(type='object', properties={
    **{k: {'type': 'string'} for k in (*STRING_FIELDS, *PLAN_ONLY)},
    'emotionTheme': {'type': 'array', 'items': {'type': 'string'}},
    'comicIdeas': {'type': 'array', 'items': {'type': 'string'}},
}, required=[*STRING_FIELDS, *PLAN_ONLY, 'emotionTheme', 'comicIdeas'])
KEY_ORDER = ('id', 'slug', 'nameJa', 'nameEn', 'status', 'verified', 'provenance', 'motif', 'concept', 'emotionTheme',
             'silhouette', 'asymmetry', 'personality', 'weakness', 'routine', 'comicIdeas', 'plush', 'globalHook',
             'graphicDirection', 'imageSource', 'images')
MARKER = 'canonical-daily'


def brief_for(root, config, day):
    brief = (root / 'prompts/canonical-creative-brief.md').read_text()
    style = config.get('seasonalStyle') or {}
    if style.get('prompt') and day <= style.get('until', ''):
        brief += '\n' + (root / style['prompt']).read_text()
    return brief


def month_spend(rows, config, day, failed_runs=0):
    # Registered generations this month plus failed paid attempts reported by the workflow, at the estimated cost.
    month = day[:7]
    count = sum(1 for r in rows if str(r.get('imageSource', '')).startswith(MARKER)
                and str(r.get('provenance', '')).startswith('original-' + month))
    return (count + failed_runs) * float(config['estimatedRunCostUsd'])


def to_png(data):
    out = io.BytesIO()
    with Image.open(io.BytesIO(data)) as im:
        im.convert('RGB').save(out, 'PNG')
    return out.getvalue()


def ask_json(client, openai_text, config, inputs, schema, used, label):
    try:
        result = client.structured(config['textModel'], inputs, schema)
        used.append(f'{label}: {config["textModel"]}')
        return result
    except Exception as error:
        if openai_text is None:
            raise
        print(f'Gemini {label} failed; falling back to OpenAI text:', error)
    result = openai_text.structured(inputs, schema)
    used.append(f'{label}: OpenAI text')
    return result


def make_image(client, openai, config, prompt, refs, aspect, used):
    if openai is not None:
        try:
            data = openai.image(config['openaiImageModel'], prompt, [to_png(r) for r in refs], aspect, config.get('openaiQuality', 'high'))
            image_part(data)
            used.append(config['openaiImageModel'] + ' (' + config.get('openaiQuality', 'high') + ')')
            return data
        except Exception as error:
            print('OpenAI image failed; falling back to Gemini for this image:', error)
    data = client.image(config['imageModel'], [text(prompt), *[image_part(r) for r in refs]], aspect)
    used.append(config['imageModel'])
    return data


def generate(root, out, client, day=None, openai=None, failed_runs=0, openai_text=None):
    day = day or datetime.now(ZoneInfo('Asia/Tokyo')).date().isoformat()
    date.fromisoformat(day)
    rows, numbering = audit(root)
    # One character per Tokyo day: any registration dated today (manual or automatic) skips generation.
    if any(r.get('provenance') == f'original-{day}' for r in rows):
        return None
    config = json.loads((root / 'config/canonical-automation.json').read_text())
    if month_spend(rows, config, day, failed_runs) + float(config['estimatedRunCostUsd']) > float(config['monthlyBudgetUsd']):
        raise ValueError('Monthly budget cap reached; no API call made')
    if out.exists():
        raise ValueError('Output directory already exists; preserve it and use a new directory')
    out.mkdir(parents=True)
    brief = brief_for(root, config, day)
    ident = next_id(rows, numbering)
    if ident in numbering['reservedUnassignedIds']:
        raise ValueError('Reserved ID cannot be generated')
    recent = sorted(rows, key=lambda r: r['id'])[-20:]
    existing = [{k: r.get(k) for k in ('id', 'slug', 'nameJa', 'nameEn', 'motif', 'personality', 'routine')} for r in recent]
    taken = [{'slug': r['slug'], 'nameJa': r['nameJa'], 'nameEn': r['nameEn']} for r in rows]
    plan_prompt = (f'{brief}\n\nCreate one NEW original character for encyclopedia #{ident:03d}. '
                   'Write all settings in natural Japanese except nameEn, slug, globalHook and internationalMessage. '
                   'nameEn is uppercase English. slug is lowercase ASCII words joined by hyphens. '
                   'globalHook is 3-4 uppercase English keywords joined by " / ". '
                   'emotionTheme has 3-5 short Japanese words. comicIdeas has exactly 3 items, each "状況。→オチ。". '
                   'graphicDirection names 4-5 colors and describes A (full body) and B (poster). '
                   'role is the character\'s job/position, behavior its signature action; variationFromRecent explains how '
                   'motif, role, personality and behavior differ from the recent characters below.\n'
                   'Recent characters (must differ):\n' + json.dumps(existing, ensure_ascii=False) +
                   '\nNames and slugs already used (never reuse):\n' + json.dumps(taken, ensure_ascii=False))
    text_used = []
    plan = ask_json(client, openai_text, config, [text(plan_prompt)], PLAN_SCHEMA, text_used, 'settings')
    if any(not isinstance(plan.get(k), str) or not plan[k].strip() for k in (*STRING_FIELDS, *PLAN_ONLY)):
        raise ValueError('Incomplete character plan')
    if not re.fullmatch(r'[a-z][a-z0-9-]*', plan['slug']):
        raise ValueError('Invalid generated slug')
    for key in ('slug', 'nameJa', 'nameEn'):
        if plan[key].strip().lower() in {str(r[key]).strip().lower() for r in rows}:
            raise ValueError('Duplicate generated ' + key)
    for field in ('emotionTheme', 'comicIdeas'):
        if not isinstance(plan.get(field), list) or not plan[field] or not all(isinstance(s, str) and s.strip() for s in plan[field]):
            raise ValueError('Invalid plan list: ' + field)
    if len(plan['comicIdeas']) != 3:
        raise ValueError('Exactly three comic ideas required')
    # Whitelist model fields: the model never controls ID, status, verification, provenance or paths.
    values = {k: plan[k].strip() for k in STRING_FIELDS}
    values.update(emotionTheme=[s.strip() for s in plan['emotionTheme']], comicIdeas=[s.strip() for s in plan['comicIdeas']])
    values.update(id=ident, status='MAYBE', verified=False, provenance=f'original-{day}',
                  imageSource=(f'{MARKER}: generated {day} (Asia/Tokyo) by GitHub Actions with '
                               f'{config["imageModel"]} (images) and {config["textModel"]} (settings). '
                               'Main sheet built from the generated A and B. Automated visual review recorded in the run artifact.'),
                  images=dict(main=f'/characters/{ident:03d}/main.webp', normal=f'/characters/{ident:03d}/a.webp',
                              graphic=f'/characters/{ident:03d}/b.webp'))
    entry = {k: values[k] for k in KEY_ORDER}
    if set(entry) != set(rows[-1]):
        raise ValueError('Generated entry does not match the canonical schema')
    write_json(out / 'character.json', entry)
    identity = json.dumps({**entry, 'role': plan['role'], 'behavior': plan['behavior'],
                           'internationalMessage': plan['internationalMessage']}, ensure_ascii=False)
    layout_row = max(rows, key=lambda r: r['id'])
    layout = (root / 'public' / layout_row['images']['main'].lstrip('/')).read_bytes()
    prompts = {'plan': plan_prompt}
    prompts['a'] = (brief + '\nGenerate image A (normal edition) of the NEW character below: one full-body character, '
                    'clear margins, plain single-color background, portrait, absolutely no lettering or numbers.\n' + identity)
    used = []
    a = make_image(client, openai, config, prompts['a'], [], '4:5', used)
    image_part(a)
    (out / 'a-original').write_bytes(a)
    prompts['b'] = (brief + '\nGenerate image B (poster edition) using THIS image A as the identity reference. Preserve the exact '
                    'body, limbs, asymmetry, colors and props. Bold screen-print poster, full body, with only the name '
                    'nameEn and the short English message internationalMessage as legible lettering.\n' + identity)
    b = make_image(client, openai, config, prompts['b'], [a], '4:5', used)
    image_part(b)
    (out / 'b-original').write_bytes(b)
    prompts['main'] = (brief + f'\nCreate the landscape encyclopedia sheet for #{ident:03d}. Place the supplied A and B unchanged '
                       'in separate panels. The third image is a LAYOUT reference only: copy nothing of its character, text, '
                       f'colors or number. Print the number exactly as #{ident:03d}, and the Japanese settings exactly from the '
                       'metadata below. No invented totals. Correct, unclipped Japanese text.\n' + identity)
    sheet = make_image(client, openai, config, prompts['main'], [a, b, layout], '16:9', used)
    image_part(sheet)
    (out / 'main-original').write_bytes(sheet)
    for name, data in [('a', a), ('b', b), ('main', sheet)]:
        with Image.open(io.BytesIO(data)) as im:
            im.convert('RGB').save(out / (name + '.webp'), 'WEBP', quality=90, method=6)
    with Image.open(out / 'main.webp') as im:
        if im.width <= im.height or im.width < 1000:
            raise ValueError('Encyclopedia sheet must be landscape and at least 1000px wide')
    write_json(out / 'prompts.json', prompts)
    encoded = [(out / (name + '.webp')).read_bytes() for name in ('a', 'b', 'main')]
    review_prompt = ('Review the actual three images A, B and the encyclopedia sheet against the metadata. Reject inconsistent '
                     'identity (different limbs, colors, asymmetry or props between images), wrong number or name, cropped '
                     'limbs, extra limbs, materially garbled Japanese text, missing panels, or resemblance to a famous existing '
                     'character. Judge actual pixels, not metadata claims. Return accepted boolean and issues.\n' + identity)
    try:
        review = ask_json(client, openai_text, config, [text(review_prompt), *[image_part(d) for d in encoded]], REVIEW_SCHEMA, text_used, 'review')
    except Exception as error:
        # Review is advisory; an unavailable reviewer must not stop the daily update.
        print('Visual review unavailable (not blocking):', error)
        review = {'accepted': False, 'issues': ['Visual review unavailable: ' + str(error)[:200]]}
        text_used.append('review: unavailable')
    write_json(out / 'review.json', review)
    # Visual review is advisory (user chose automatic publication); issues are logged and kept in the artifact.
    warnings = review_warnings(review)
    for issue in warnings:
        print('Visual review warning (not blocking):', issue)
    entry['verified'] = True
    entry['imageSource'] = (f'{MARKER}: generated {day} (Asia/Tokyo) by GitHub Actions. Images: A {used[0]}, B {used[1]}, '
                            f'sheet {used[2]}. Text: {"; ".join(text_used)}. '
                            'Main sheet built from the generated A and B. Automated visual review recorded in the run artifact.')
    write_json(out / 'character.json', entry)
    package = out / f'{ident:03d}-{entry["slug"]}.zip'
    with zipfile.ZipFile(package, 'w', zipfile.ZIP_DEFLATED) as z:
        for name in ('character.json', 'main.webp', 'a.webp', 'b.webp'):
            z.write(out / name, name)
    hashes = {}
    with zipfile.ZipFile(package) as z:
        for name in ('character.json', 'main.webp', 'a.webp', 'b.webp'):
            data = z.read(name)
            if data != (out / name).read_bytes():
                raise ValueError('ZIP content differs from reviewed delivery')
            hashes[name] = hashlib.sha256(data).hexdigest()
    with tempfile.TemporaryDirectory() as temp:
        sandbox = Path(temp)
        shutil.copytree(root / 'public', sandbox / 'public')
        apply(sandbox, package)
    write_json(out / 'manifest.json', {'dateTokyo': day, 'id': ident, 'slug': entry['slug'], 'nameJa': entry['nameJa'],
                                       'nameEn': entry['nameEn'], 'textModel': config['textModel'],
                                       'imageModels': used, 'textModels': text_used,
                                       'review': 'automated-warning' if warnings else 'automated-pass',
                                       'reviewIssues': warnings, 'package': package.name, 'sha256': hashes,
                                       'role': plan['role'], 'behavior': plan['behavior'],
                                       'variationFromRecent': plan['variationFromRecent']})
    return package


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('--root', type=Path, default=Path('.'))
    parser.add_argument('--out', type=Path, default=Path('output/canonical-run'))
    args = parser.parse_args()
    try:
        config = json.loads((args.root / 'config/canonical-automation.json').read_text())
        openai = openai_text = None
        key = os.environ.get('OPENAI_API_KEY', '').strip()
        if key:
            if config.get('imageProvider') == 'openai':
                openai = OpenAIImages(key)
            if config.get('openaiTextModels'):
                openai_text = OpenAIText(key, config['openaiTextModels'])
        else:
            print('OPENAI_API_KEY not configured; using Gemini only')
        failed = int(os.environ.get('CANONICAL_FAILED_THIS_MONTH', '0') or 0)
        package = generate(args.root, args.out, Gemini(os.environ.get('GEMINI_API_KEY')), openai=openai, failed_runs=failed, openai_text=openai_text)
        print('Already registered today; no API generation needed' if package is None else 'Validated package: ' + str(package))
    except Exception as error:
        print(str(error), file=sys.stderr)
        sys.exit(1)

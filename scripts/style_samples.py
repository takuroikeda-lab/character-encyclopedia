"""Generate style comparison samples of one registered character. Never writes to public/ or commits."""
import argparse
import io
import json
import os
from pathlib import Path
from PIL import Image
from openai_images import OpenAIImages

STYLES = {
    '1990s-theatrical': ('1990年代の劇場用長編アニメーションを思わせる手描きの作風。特定の作品・スタジオ・キャラクターには似せない。'
                         '強弱のある柔らかい手描きの輪郭線、部位ごとに色を変えた線、2〜3段の陰影とハイライト、暖かく豊かな色、'
                         '表情豊かで演技のあるポーズ、丸みと流れる曲線、水彩やグアッシュ風に描き込んだ背景。'),
    '1990s-tv-cartoon': ('1990年代のアメリカのTVカートゥーンを思わせる作風。特定の番組・スタジオ・キャラクターには似せない。'
                         '太くわざと崩した輪郭線、陰影の少ないベタ塗り、ネオン寄りのどぎつい色とくすんだ色の変な組み合わせ、'
                         '極端なデフォルメ（誇張した目玉や歯、ひょろ長い手足）、過剰なギャグ顔のリアクション、歪んだ遠近の背景。'),
    'japanese-anime': ('日本のTVアニメを思わせる作風。特定の作品・スタジオ・キャラクターには似せない。'
                       '細く均一でクリーンな輪郭線、2段のアニメ塗りとくっきりしたハイライト、大きく光の入った表情豊かな目、'
                       'ダイナミックなポーズと構図、効果線や簡潔な背景。'),
}


def main(root, out, key, char_id):
    rows = json.loads((root / 'public/characters.json').read_text())
    row = next(r for r in rows if r['id'] == char_id)
    ref = root / 'public' / row['images']['normal'].lstrip('/')
    png = io.BytesIO()
    with Image.open(ref) as im:
        im.convert('RGB').save(png, 'PNG')
    identity = json.dumps({k: row[k] for k in ('nameJa', 'nameEn', 'motif', 'silhouette', 'asymmetry', 'personality', 'graphicDirection')}, ensure_ascii=False)
    client = OpenAIImages(key, max_calls=len(STYLES))
    out.mkdir(parents=True, exist_ok=False)
    prompts = {}
    for name, style in STYLES.items():
        prompt = (f'Redraw the SAME character shown in the reference image as a style sample. Keep its identity exactly: '
                  f'body shape, limbs, asymmetry, props and color palette. Change only the drawing style to: {style} '
                  'One full-body character, portrait, simple background, absolutely no text, letters or numbers.\n' + identity)
        prompts[name] = prompt
        data = client.image('gpt-image-2', prompt, [png.getvalue()], '4:5', 'high')
        with Image.open(io.BytesIO(data)) as im:
            im.convert('RGB').save(out / f'{char_id:03d}-{name}.png', 'PNG')
        print('generated', name)
    (out / 'prompts.json').write_text(json.dumps(prompts, ensure_ascii=False, indent=2))


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('--id', type=int, default=85)
    parser.add_argument('--out', type=Path, default=Path('output/style-samples'))
    args = parser.parse_args()
    main(Path('.'), args.out, os.environ.get('OPENAI_API_KEY', '').strip(), args.id)
